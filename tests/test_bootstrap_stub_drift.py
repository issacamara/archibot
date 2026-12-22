# ruff: noqa: E501
"""T3 drift test (issue #157, ADR-013, design section 12.2 and 12.12 item 6).

The registration stub on `main` is embedded in docs/architecture/bootstrap-apply-design.md section 12.2.
It is valid only while its `name`, trigger and inputs equal those of .github/workflows/bootstrap-apply.yml
and while it stays inert. `analyze` returns one message per violated property; the committed pair must
produce none and every mutated copy must produce a message naming the differing key.

Hermetic: no network, git history, git binary or GitHub access. The blob ID is computed in Python with
`git hash-object --stdin` semantics: sha1(b"blob <len>\\0" + content). The content is the fenced block body
exactly as it stands between the fence lines: UTF-8, LF line endings, one trailing newline (the newline
before the closing fence), no BOM. This equals `git hash-object` of the delivered stub file when that
file is the block body byte for byte (verified against the approved blob ID below).
"""

import hashlib
import re
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_bootstrap_workflows as cbw  # noqa: E402

DESIGN = ROOT / "docs/architecture/bootstrap-apply-design.md"
WORKFLOW = ROOT / ".github/workflows/bootstrap-apply.yml"
STUB_BLOB = "9398e91b4a6224305e4cfc8fb9e031f90e08238b"
# Anchor: the section 12.2 heading line (the text after the number may change); the block is the single
# fenced yaml block between that heading and the next heading of the same or a higher level.
HEADING = re.compile(r"^### 12\.2\b.*$", re.MULTILINE)
NEXT_HEADING = re.compile(r"^#{1,3} ", re.MULTILINE)
FENCE = re.compile(r"^```yaml[ \t]*\n(.*?)^```[ \t]*$", re.MULTILINE | re.DOTALL)


def blob_id(text):
    data = text.encode("utf-8")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # noqa: S324 - git object id


def extract_stub(design_text):
    """Return the stub block text; fail loudly unless the anchor and the block each occur exactly once."""
    heads = HEADING.findall(design_text)
    if len(heads) != 1:
        raise ValueError(
            f"design section 12.2 heading found {len(heads)} times, expected exactly 1"
        )
    start = HEADING.search(design_text).end()
    # The next heading outside any fenced block ends the section (YAML comments inside the block start with #).
    end, in_fence, pos = len(design_text), False, start
    for line in design_text[start:].splitlines(keepends=True):
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and NEXT_HEADING.match(line):
            end = pos
            break
        pos += len(line)
    section = design_text[start:end]
    blocks = FENCE.findall(section)
    if len(blocks) != 1:
        raise ValueError(
            f"design section 12.2 has {len(blocks)} fenced yaml blocks, expected exactly 1"
        )
    return blocks[0]


def load(text):
    return yaml.load(text, Loader=cbw._Loader)  # noqa: S506 - SafeLoader subclass


def on_of(doc):
    return doc.get("on", doc.get(True))


def analyze(stub_text, real_text, check_blob=True):  # noqa: C901, PLR0912 - flat list of independent checks
    v = []
    try:
        stub = load(stub_text)
        real = load(real_text)
    except yaml.YAMLError as exc:
        return [f"cannot parse YAML: {str(exc).splitlines()[0]}"]
    if not isinstance(stub, dict) or not isinstance(real, dict):
        return ["stub or real workflow is not a mapping"]

    if check_blob and blob_id(stub_text) != STUB_BLOB:
        v.append(f"blob ID of the stub is {blob_id(stub_text)}, expected {STUB_BLOB}")

    # drift against the real workflow
    if stub.get("name") != real.get("name"):
        v.append(f"drift: name differs ({stub.get('name')!r} vs {real.get('name')!r})")
    s_on, r_on = on_of(stub), on_of(real)
    if cbw.triggers(stub) != {"workflow_dispatch"}:
        v.append("stub trigger is not exactly workflow_dispatch")
    if cbw.triggers(real) != cbw.triggers(stub):
        v.append("drift: on triggers differ")
    s_in = (s_on or {}).get("workflow_dispatch", {}) if isinstance(s_on, dict) else {}
    r_in = (r_on or {}).get("workflow_dispatch", {}) if isinstance(r_on, dict) else {}
    s_inputs = (s_in or {}).get("inputs", {})
    r_inputs = (r_in or {}).get("inputs", {})
    if set(s_inputs) != set(r_inputs):
        v.append(
            f"drift: inputs names differ ({sorted(s_inputs)} vs {sorted(r_inputs)})"
        )
    for key in sorted(set(s_inputs) & set(r_inputs)):
        for attr in sorted(set(s_inputs[key]) | set(r_inputs[key])):
            if s_inputs[key].get(attr) != r_inputs[key].get(attr):
                v.append(f"drift: input {key}.{attr} differs")
    if s_on != r_on:
        v.append("drift: on differs")

    # inertness of the stub
    if re.search(r"\$\{\{", stub_text):
        v.append("stub contains ${{")
    if re.search(r"^\s*-?\s*uses\s*:", stub_text, re.MULTILINE):
        v.append("stub has uses")
    for key in ("environment", "secrets", "concurrency"):
        if re.search(rf"^\s*-?\s*{key}\s*:", stub_text, re.MULTILINE):
            v.append(f"stub has {key}")
    if stub.get("permissions") != {}:
        v.append("stub top-level permissions is not {}")
    jobs = stub.get("jobs")
    if not isinstance(jobs, dict) or len(jobs) != 1:
        v.append("stub does not have exactly one job")
        return v
    job = next(iter(jobs.values()))
    if job.get("permissions") != {}:
        v.append("stub job permissions is not {}")
    for key in (
        "environment",
        "secrets",
        "uses",
        "concurrency",
        "needs",
        "services",
        "container",
    ):
        if key in job:
            v.append(f"stub job has {key}")
    steps = job.get("steps")
    if not isinstance(steps, list) or len(steps) != 1:
        v.append("stub job does not have exactly one step")
        return v
    step = steps[0]
    if set(step) - {"name", "run"} or "run" not in step:
        v.append("stub step is not a plain run step")
        return v
    lines = [
        ln.strip()
        for ln in step["run"].splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    if not lines or lines[-1] != "exit 1":
        v.append("stub step does not end with exit 1")
    if any(re.search(r"\|\||\bset\s+\+e\b|\btrue\b|exit\s+0", ln) for ln in lines):
        v.append("stub step can succeed (|| / set +e / true / exit 0)")
    return v


@pytest.fixture(scope="module")
def stub():
    return extract_stub(DESIGN.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def real():
    return WORKFLOW.read_text(encoding="utf-8")


def test_pair_has_no_violations(stub, real):
    assert analyze(stub, real) == []


def test_stub_blob_id_is_the_approved_one(stub):
    assert blob_id(stub) == STUB_BLOB


def test_blob_id_helper_matches_git_semantics():
    # `printf 'hello\n' | git hash-object --stdin`
    assert blob_id("hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"


def mutate(text, old, new, count=1):
    assert text.count(old) >= 1, f"mutation anchor not found: {old!r}"
    return text.replace(old, new, count)


# (target, old, new, expected message fragment). target "stub" mutates the stub, "real" the real workflow.
MUTATIONS = {
    "stub-renamed": (
        "stub",
        "name: Bootstrap apply\n",
        "name: Bootstrap apply2\n",
        "name differs",
    ),
    "real-renamed": (
        "real",
        "name: Bootstrap apply\n",
        "name: Bootstrap apply2\n",
        "name differs",
    ),
    "stub-extra-trigger": (
        "stub",
        "on:\n  workflow_dispatch:",
        "on:\n  push:\n  workflow_dispatch:",
        "trigger",
    ),
    "real-extra-trigger": (
        "real",
        "on:\n  workflow_dispatch:",
        "on:\n  push:\n  workflow_dispatch:",
        "trigger",
    ),
    "stub-input-removed": (
        "stub",
        "      expected_commit:\n        description: Approved implementation merge commit recorded on issue 126 (40 lowercase hex characters)\n        required: true\n        type: string\n",
        "",
        "inputs names differ",
    ),
    "real-input-removed": (
        "real",
        "      expected_commit:\n        description: Approved implementation merge commit recorded on issue 126 (40 lowercase hex characters)\n        required: true\n        type: string\n",
        "",
        "inputs names differ",
    ),
    "stub-input-added": (
        "stub",
        "      expected_commit:\n",
        "      extra:\n        type: string\n      expected_commit:\n",
        "inputs names differ",
    ),
    "real-input-added": (
        "real",
        "      expected_commit:\n",
        "      extra:\n        type: string\n      expected_commit:\n",
        "inputs names differ",
    ),
    "stub-input-type": (
        "stub",
        "        required: true\n        type: string",
        "        required: true\n        type: number",
        "expected_commit.type differs",
    ),
    "real-input-type": (
        "real",
        "        required: true\n        type: string",
        "        required: true\n        type: number",
        "expected_commit.type differs",
    ),
    "stub-required-flip": (
        "stub",
        "        description: Bootstrap stage to plan and apply\n        required: true",
        "        description: Bootstrap stage to plan and apply\n        required: false",
        "stage.required differs",
    ),
    "real-required-flip": (
        "real",
        "        description: Bootstrap stage to plan and apply\n        required: true",
        "        description: Bootstrap stage to plan and apply\n        required: false",
        "stage.required differs",
    ),
    "stub-default-added": (
        "stub",
        "        required: true\n        type: string",
        "        required: true\n        default: abc\n        type: string",
        "expected_commit.default differs",
    ),
    "real-default-added": (
        "real",
        "        required: true\n        type: string",
        "        required: true\n        default: abc\n        type: string",
        "expected_commit.default differs",
    ),
    "stub-option-changed": (
        "stub",
        "          - identity-prune",
        "          - identity-other",
        "stage.options differs",
    ),
    "real-option-changed": (
        "real",
        "          - identity-prune",
        "          - identity-other",
        "stage.options differs",
    ),
    "stub-description-changed": (
        "stub",
        "Bootstrap stage to plan",
        "Bootstrap stage to run",
        "stage.description differs",
    ),
    "real-description-changed": (
        "real",
        "Bootstrap stage to plan",
        "Bootstrap stage to run",
        "stage.description differs",
    ),
    "stub-uses": (
        "stub",
        "      - name: Refuse to run\n",
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n      - name: Refuse to run\n",
        "stub has uses",
    ),
    "stub-environment": (
        "stub",
        "    timeout-minutes: 2\n",
        "    timeout-minutes: 2\n    environment: bootstrap-dev\n",
        "stub has environment",
    ),
    "stub-secrets": (
        "stub",
        "    timeout-minutes: 2\n",
        "    timeout-minutes: 2\n    secrets: inherit\n",
        "stub has secrets",
    ),
    "stub-concurrency": (
        "stub",
        "permissions: {}\n\njobs:",
        "permissions: {}\n\nconcurrency:\n  group: x\n\njobs:",
        "stub has concurrency",
    ),
    "stub-top-permissions": (
        "stub",
        "permissions: {}\n\njobs:",
        "permissions:\n  contents: read\n\njobs:",
        "top-level permissions",
    ),
    "stub-job-permissions": (
        "stub",
        "    permissions: {}\n    steps:",
        "    permissions:\n      contents: read\n    steps:",
        "job permissions",
    ),
    "stub-second-job": (
        "stub",
        "jobs:\n",
        "jobs:\n  other:\n    runs-on: ubuntu-latest\n    steps:\n      - run: exit 1\n",
        "exactly one job",
    ),
    "stub-second-step": (
        "stub",
        "      - name: Refuse to run\n",
        "      - run: echo hi\n      - name: Refuse to run\n",
        "exactly one step",
    ),
    "stub-expression": (
        "stub",
        "Dispatch the real workflow",
        "Dispatch ${{ github.ref }} the real workflow",
        "stub contains ${{",
    ),
    "stub-exit-zero": ("stub", "          exit 1\n", "          exit 0\n", "exit 1"),
    "stub-or-true": (
        "stub",
        "          exit 1\n",
        "          exit 1 || true\n",
        "exit 1",
    ),
    "stub-comment-edit": (
        "stub",
        "# Registration stub",
        "# Registration stubs",
        "blob ID",
    ),
    "stub-trailing-newline": ("stub", "exit 1\n", "exit 1\n\n", "blob ID"),
}


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_mutation_is_rejected(stub, real, name):
    target, old, new, fragment = MUTATIONS[name]
    s, r = stub, real
    if target == "stub":
        s = mutate(stub, old, new)
    else:
        r = mutate(real, old, new)
    found = analyze(s, r)
    assert any(fragment in m for m in found), (name, found)
    if not fragment.startswith("blob"):
        # the structural property fails on its own, independent of the blob ID
        structural = analyze(s, r, check_blob=False)
        assert any(fragment in m for m in structural), (name, structural)


def test_extraction_fails_loudly_without_the_block():
    with pytest.raises(ValueError, match="heading"):
        extract_stub("# doc\n\nno section\n")
    with pytest.raises(ValueError, match="fenced yaml blocks"):
        extract_stub("### 12.2 The stub\n\ntext only\n\n### 12.3 next\n")
    two = "### 12.2 The stub\n\n```yaml\na: 1\n```\n\n```yaml\nb: 2\n```\n"
    with pytest.raises(ValueError, match="fenced yaml blocks"):
        extract_stub(two)


def test_extraction_tolerates_text_around_the_block():
    text = "### 12.2 Renamed heading (x)\n\nprose\n\n```yaml\na: 1\n```\n\nmore prose\n\n### 12.3 next\n\n```yaml\nb: 2\n```\n"
    assert extract_stub(text) == "a: 1\n"
