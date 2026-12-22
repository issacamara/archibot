#!/usr/bin/env python3
"""Preflight static checks for the bootstrap apply workflow.

ADR-012 (bootstrap), design section 4.2 job 1 (`preflight`), threat BT2. Usage:

    preflight.py --expected-commit <40 lowercase hex> [--repo-root DIR]
                 [--require-workflow] [--require-run-identity]
                 [--skip-guard-tests]

This is an ACCIDENTAL-DRIFT check, not the control. It runs inside the
workflow file a malicious merge could edit, so a modified workflow can drop it.
The control is the owner comparing the commit SHA on each approval prompt with
the SHA recorded on issue #126 (design R1). The two audit values it prints (the
tree ID of infra/bootstrap and the blob ID of bootstrap-apply.yml) are
convenience values only and are not compared against anything.

It runs before any secret exists, so it is strict and fails closed:
- `--expected-commit` must be exactly 40 lowercase hex characters and equal
  `git rev-parse HEAD`. It is validated before any subprocess is started and is
  never passed to git, a shell, eval or exec.
- Terraform sources are tokenized (comments, quoted strings with escapes and
  interpolation, heredocs) and parsed into blocks; a raw text search is not
  used. Any lexical or structural oddity fails the run.
- `--require-run-identity` (used by the workflow) asserts, before anything else,
  that GITHUB_WORKFLOW_SHA, GITHUB_SHA and `--expected-commit` are identical
  40 lowercase hex values. A workflow file that is not the one at the approved
  commit (for example the registration stub on main) or a dispatch on another
  ref makes them differ. Design section 12.6 and 12.11 (Q5). Any empty,
  missing, malformed or different value fails; malformed values are not echoed.
- Missing `.github/workflows/bootstrap-apply.yml`: the workflow arrives in
  issue #135. By default its absence is reported as `ABSENT` in the audit
  values and does not fail. `--require-workflow` (to be used by the workflow
  itself) turns absence into a failure.
- The guard unit tests (tests/test_bootstrap_guard.py) run in a bounded
  subprocess with fixed arguments, only when every earlier check passed.

Exit codes: 0 all checks passed, 1 a check failed, 2 usage error.
Standard library only. No network. No Terraform.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess  # nosec B404 - fixed argument lists, no shell
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
BOOTSTRAP_REL = "infra/bootstrap"
WORKFLOW_REL = ".github/workflows/bootstrap-apply.yml"
GUARD_TESTS_REL = "tests/test_bootstrap_guard.py"

COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}")
MAX_FILE_BYTES = 1024 * 1024
MAX_FILES = 2000
MAX_VIOLATIONS = 100
GUARD_TESTS_TIMEOUT = 600
GIT_TIMEOUT = 30

# Allowed sets, from the design (section 4.4 configuration assertions).
ALLOWED_PROVIDER_NAMES = frozenset({"google"})
ALLOWED_PROVIDER_SOURCES = frozenset({("google", "hashicorp/google")})
ALLOWED_LOCK_PROVIDERS = frozenset({"registry.terraform.io/hashicorp/google"})
ALLOWED_DATA_TYPES = frozenset({"google_project"})
ALLOWED_TOP_LEVEL = frozenset(
    {
        "terraform",
        "provider",
        "variable",
        "output",
        "locals",
        "resource",
        "data",
        "moved",
    }
)
ALLOWED_TERRAFORM_CHILDREN = frozenset({"required_providers"})
ALLOWED_JSON_TERRAFORM_KEYS = frozenset({"required_providers", "required_version"})
# Identifier tokens (outside comments, strings and heredocs) that fail anywhere.
TRIPWIRES = {
    "provisioner": "provisioner block",
    "local-exec": "local-exec provisioner",
    "remote-exec": "remote-exec provisioner",
    "backend": "backend block",
    "module": "module call",
}
RC_NAMES = frozenset({".terraformrc", "terraform.rc"})
FORBIDDEN_COMPONENTS = frozenset({".terraform", ".terraform.d"})
LOCK_NAME = ".terraform.lock.hcl"

ESCAPES = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
NUMBER = re.compile(r"[0-9][0-9A-Za-z_.]*")
HEREDOC_HEAD = re.compile(r"<<(-?)([A-Za-z_][A-Za-z0-9_-]*)\r?\n")
OPS = frozenset("[]()=,.:?!<>+-*/%&|^~@{}")


class ParseError(Exception):
    """The source is not something this checker understands: fail closed."""


@dataclass
class Tok:
    kind: str  # id, str, tstr (string with a template), num, op, nl, hd
    val: str
    pos: int


@dataclass
class Attr:
    name: str
    toks: list[Tok]
    pos: int


@dataclass
class Block:
    name: str
    labels: list[str]
    body: list[Attr | Block]
    pos: int


@dataclass
class Report:
    violations: list[str] = field(default_factory=list)

    def add(self, rule: str, where: str, detail: str) -> None:
        if len(self.violations) < MAX_VIOLATIONS:
            self.violations.append(f"[{rule}] {where}: {safe(detail)}")
        elif len(self.violations) == MAX_VIOLATIONS:
            self.violations.append("[truncated] further violations omitted")


def safe(text: str, limit: int = 200) -> str:
    """Printable ASCII only, bounded: file names and detail never carry raw bytes."""
    out = "".join(c if 32 <= ord(c) < 127 else "?" for c in text)
    return out if len(out) <= limit else out[:limit] + "..."


# ----------------------------- HCL tokenizer --------------------------------


def _scan_string(text: str, i: int) -> tuple[str, bool, int]:
    """`i` is just after the opening quote. Returns (decoded, has_template, end)."""
    out: list[str] = []
    template = False
    n = len(text)
    while i < n:
        c = text[i]
        if c == '"':
            return "".join(out), template, i + 1
        if c == "\n":
            raise ParseError("newline inside a quoted string")
        if c == "\\":
            i += 1
            if i >= n:
                break
            e = text[i]
            if e in ESCAPES:
                out.append(ESCAPES[e])
                i += 1
            elif e in "uU":
                width = 4 if e == "u" else 8
                digits = text[i + 1 : i + 1 + width]
                if len(digits) != width or not re.fullmatch(r"[0-9A-Fa-f]+", digits):
                    raise ParseError("bad unicode escape")
                try:
                    out.append(chr(int(digits, 16)))
                except (ValueError, OverflowError) as exc:
                    raise ParseError("bad unicode escape") from exc
                i += 1 + width
            else:
                raise ParseError("unknown string escape")
            continue
        if text.startswith("$${", i) or text.startswith("%%{", i):
            out.append(text[i] + "{")
            i += 3
            continue
        if text.startswith("${", i) or text.startswith("%{", i):
            template = True
            _, i = _lex(text, i + 2, True)
            continue
        out.append(c)
        i += 1
    raise ParseError("unterminated string")


def _scan_heredoc(text: str, i: int, marker: str) -> int:
    """`i` is the start of the first body line. Returns the position after the
    terminator line. The earliest plausible terminator (a line whose stripped
    text is the marker) ends the heredoc, so this checker never reads further
    than Terraform could."""
    n = len(text)
    while i < n:
        nl = text.find("\n", i)
        line_end = n if nl < 0 else nl
        if text[i:line_end].strip() == marker:
            return line_end
        j = i
        while j < line_end:
            if text.startswith("$${", j) or text.startswith("%%{", j):
                j += 3
            elif text.startswith("${", j) or text.startswith("%{", j):
                _, j = _lex(text, j + 2, True)
                nl = text.find("\n", j)
                line_end = n if nl < 0 else nl
            else:
                j += 1
        if nl < 0:
            break
        i = nl + 1
    raise ParseError("unterminated heredoc")


def _lex(text: str, i: int, interp: bool) -> tuple[list[Tok], int]:
    toks: list[Tok] = []
    n = len(text)
    depth = 0
    while i < n:
        c = text[i]
        if c == "\n":
            toks.append(Tok("nl", "", i))
            i += 1
        elif c in " \t\r":
            i += 1
        elif c == "#" or text.startswith("//", i):
            nl = text.find("\n", i)
            i = n if nl < 0 else nl
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                raise ParseError("unterminated block comment")
            i = end + 2
        elif c == '"':
            val, template, j = _scan_string(text, i + 1)
            toks.append(Tok("tstr" if template else "str", val, i))
            i = j
        elif text.startswith("<<", i):
            m = HEREDOC_HEAD.match(text, i)
            if not m:
                raise ParseError("malformed heredoc start")
            i = _scan_heredoc(text, m.end(), m.group(2))
            toks.append(Tok("hd", "", i))
        elif IDENT.match(text, i):
            m = IDENT.match(text, i)
            assert m  # noqa: S101 - narrowed above
            toks.append(Tok("id", m.group(0), i))
            i = m.end()
        elif c.isdigit() and c.isascii():
            m = NUMBER.match(text, i)
            assert m  # noqa: S101
            toks.append(Tok("num", m.group(0), i))
            i = m.end()
        elif text.startswith("::", i):
            toks.append(Tok("op", "::", i))
            i += 2
        elif c in OPS:
            if c == "{":
                depth += 1
            elif c == "}":
                if interp and depth == 0:
                    return toks, i + 1
                depth -= 1
            toks.append(Tok("op", c, i))
            i += 1
        else:
            raise ParseError(f"unexpected character U+{ord(c):04X}")
    if interp:
        raise ParseError("unterminated template interpolation")
    return toks, i


def tokenize(text: str) -> list[Tok]:
    return _lex(text, 0, False)[0]


# ------------------------------- HCL parser ---------------------------------


def _parse_body(t: list[Tok], i: int, top: bool) -> tuple[list[Attr | Block], int]:
    nodes: list[Attr | Block] = []
    n = len(t)
    while True:
        while i < n and t[i].kind == "nl":
            i += 1
        if i >= n:
            if top:
                return nodes, i
            raise ParseError("unterminated block")
        tok = t[i]
        if tok.kind == "op" and tok.val == "}":
            if top:
                raise ParseError("unbalanced closing brace")
            return nodes, i
        if tok.kind != "id":
            raise ParseError("expected an identifier")
        name, pos = tok.val, tok.pos
        i += 1
        if i < n and t[i].kind == "op" and t[i].val == "=":
            i += 1
            start, depth = i, 0
            while i < n:
                x = t[i]
                if x.kind == "op":
                    if x.val in "([{":
                        depth += 1
                    elif x.val in ")]}":
                        if depth == 0:
                            if x.val != "}":
                                raise ParseError("unbalanced bracket")
                            break
                        depth -= 1
                elif x.kind == "nl" and depth == 0:
                    break
                i += 1
            if depth != 0:
                raise ParseError("unterminated expression")
            nodes.append(Attr(name, t[start:i], pos))
            continue
        labels: list[str] = []
        while i < n and t[i].kind in ("id", "str", "tstr"):
            if t[i].kind == "tstr":
                raise ParseError("block label with a template")
            labels.append(t[i].val)
            i += 1
        if i >= n or not (t[i].kind == "op" and t[i].val == "{"):
            raise ParseError("expected '=' or a block body")
        body, i = _parse_body(t, i + 1, False)
        if i >= n or not (t[i].kind == "op" and t[i].val == "}"):
            raise ParseError("unterminated block")
        i += 1
        if i < n and t[i].kind != "nl":
            raise ParseError("unexpected tokens after a block")
        nodes.append(Block(name, labels, body, pos))


def parse_hcl(text: str) -> tuple[list[Tok], list[Attr | Block]]:
    toks = tokenize(text)
    nodes, _ = _parse_body(toks, 0, True)
    return toks, nodes


# ------------------------------ HCL rules ------------------------------------


def _required_providers(
    block: Block, where: str, rep: Report, declared: set[tuple[str, str]]
) -> None:
    for node in block.body:
        if isinstance(node, Block):
            rep.add(
                "provider-set",
                where,
                f"nested block {node.name!r} in required_providers",
            )
            continue
        toks = [x for x in node.toks if x.kind != "nl"]
        if len(toks) == 1 and toks[0].kind == "str":
            source = f"hashicorp/{node.name}"
        elif (
            toks and toks[0].kind == "op" and toks[0].val == "{" and toks[-1].val == "}"
        ):
            source = f"hashicorp/{node.name}"
            depth = 0
            for k, x in enumerate(toks):
                if x.kind == "op" and x.val in "([{":
                    depth += 1
                elif x.kind == "op" and x.val in ")]}":
                    depth -= 1
                elif (
                    depth == 1
                    and x.kind == "id"
                    and x.val == "source"
                    and k + 2 < len(toks)
                    and toks[k + 1].val == "="
                ):
                    if toks[k + 2].kind != "str":
                        rep.add(
                            "provider-set",
                            where,
                            f"{node.name}: source is not a literal",
                        )
                    else:
                        source = toks[k + 2].val
        else:
            rep.add(
                "provider-set",
                where,
                f"{node.name}: unrecognized required_providers value",
            )
            continue
        declared.add((node.name, source))


def _check_provider_attr(node: Block, where: str, rep: Report) -> None:
    for item in node.body:
        if isinstance(item, Attr) and item.name == "provider":
            first = next((x for x in item.toks if x.kind != "nl"), None)
            if first is None or first.kind != "id" or first.val != "google":
                rep.add(
                    "provider-set",
                    where,
                    f"{node.name} selects a provider other than google",
                )


def check_hcl(
    rel: str,
    text: str,
    rep: Report,
    declared: set[tuple[str, str]],
    used: set[str],
    strict_top: bool,
) -> None:
    try:
        toks, nodes = parse_hcl(text)
    except ParseError as exc:
        rep.add("parse", rel, f"cannot parse, failing closed ({exc})")
        return

    for tok in toks:
        if tok.kind == "id" and tok.val.lower() in TRIPWIRES:
            rep.add(
                "forbidden-construct",
                f"{rel}:{text.count(chr(10), 0, tok.pos) + 1}",
                TRIPWIRES[tok.val.lower()],
            )
    for k, tok in enumerate(toks[:-1]):
        nxt = toks[k + 1]
        if (
            tok.kind == "id"
            and tok.val == "provider"
            and nxt.kind == "op"
            and nxt.val == "::"
        ):
            if not (k + 2 < len(toks) and toks[k + 2].val == "google"):
                rep.add(
                    "provider-set", rel, "provider-defined function of another provider"
                )

    def where(node: Attr | Block) -> str:
        return f"{rel}:{text.count(chr(10), 0, node.pos) + 1}"

    def walk(block: Block, parents: tuple[str, ...]) -> None:
        w = where(block)
        # provisioner, backend and module are reported by the token check above
        if block.name.lower() == "cloud" and parents == ("terraform",):
            rep.add("forbidden-construct", w, "cloud (backend) block")
        for child in block.body:
            if isinstance(child, Block):
                walk(child, (*parents, block.name))

    for node in nodes:
        if isinstance(node, Attr):
            if strict_top:
                rep.add("structure", where(node), "attribute at top level")
            continue
        walk(node, ())
        w = where(node)
        if not strict_top:
            _check_tftest_block(node, w, rep)
            continue
        if node.name not in ALLOWED_TOP_LEVEL:
            rep.add("structure", w, f"top-level block {node.name!r} is not allowed")
            continue
        if node.name == "terraform":
            for child in node.body:
                if isinstance(child, Block):
                    if child.name not in ALLOWED_TERRAFORM_CHILDREN:
                        rep.add(
                            "structure", where(child), f"terraform child {child.name!r}"
                        )
                    else:
                        _required_providers(child, where(child), rep, declared)
        elif node.name == "provider":
            if len(node.labels) != 1 or node.labels[0] not in ALLOWED_PROVIDER_NAMES:
                rep.add(
                    "provider-set",
                    w,
                    f"provider {node.labels!r} is not in the allowed set",
                )
            else:
                used.add(node.labels[0])
        elif node.name in ("resource", "data"):
            _check_typed_block(node, w, rep, used)


def _check_typed_block(node: Block, w: str, rep: Report, used: set[str]) -> None:
    if len(node.labels) != 2:
        rep.add("structure", w, f"{node.name} block needs exactly a type and a name")
        return
    rtype = node.labels[0]
    if node.name == "data" and rtype not in ALLOWED_DATA_TYPES:
        rep.add("data-source", w, f"data source {rtype!r} is not in the allowed set")
    prefix = rtype.split("_", 1)[0]
    if prefix not in ALLOWED_PROVIDER_NAMES or "_" not in rtype:
        rep.add(
            "provider-set",
            w,
            f"{node.name} type {rtype!r} needs a provider other than google",
        )
    else:
        used.add(prefix)
    _check_provider_attr(node, w, rep)


def _check_tftest_block(node: Block, w: str, rep: Report) -> None:
    if node.name in ("provider", "mock_provider") and (
        len(node.labels) != 1 or node.labels[0] not in ALLOWED_PROVIDER_NAMES
    ):
        rep.add(
            "provider-set", w, f"{node.name} {node.labels!r} is not in the allowed set"
        )
    if node.name == "data":
        if len(node.labels) < 1 or node.labels[0] not in ALLOWED_DATA_TYPES:
            rep.add("data-source", w, f"data source {node.labels[:1]!r} is not allowed")


def check_lock(rel: str, text: str, rep: Report) -> None:
    try:
        _, nodes = parse_hcl(text)
    except ParseError as exc:
        rep.add("parse", rel, f"cannot parse, failing closed ({exc})")
        return
    found: set[str] = set()
    for node in nodes:
        if (
            isinstance(node, Block)
            and node.name == "provider"
            and len(node.labels) == 1
        ):
            found.add(node.labels[0])
        else:
            rep.add("provider-set", rel, "unexpected content in the lock file")
    if found != ALLOWED_LOCK_PROVIDERS:
        rep.add(
            "provider-set",
            rel,
            f"lock file providers {sorted(found)} differ from the allowed set",
        )


# ------------------------------ JSON rules -----------------------------------


def _json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ParseError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def _json_reject_constant(name: str) -> Any:
    raise ParseError(f"non-standard JSON constant {name}")


def _keys_anywhere(value: Any, depth: int = 0) -> list[str]:
    if depth > 64:
        raise ParseError("JSON nesting too deep")
    out: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            out.append(k)
            out.extend(_keys_anywhere(v, depth + 1))
    elif isinstance(value, list):
        for v in value:
            out.extend(_keys_anywhere(v, depth + 1))
    return out


def _dicts(value: Any) -> list[dict[str, Any]]:
    items = value if isinstance(value, list) else [value]
    if not all(isinstance(x, dict) for x in items):
        raise ParseError("expected JSON objects")
    return items


def check_json(
    rel: str,
    text: str,
    rep: Report,
    declared: set[tuple[str, str]],
    used: set[str],
    terraform_json: bool,
) -> None:
    try:
        doc = json.loads(
            text, object_pairs_hook=_json_pairs, parse_constant=_json_reject_constant
        )
        if not isinstance(doc, dict):
            raise ParseError("top level is not an object")
        keys = _keys_anywhere(doc)
    except (ParseError, ValueError, RecursionError) as exc:
        rep.add("parse", rel, f"cannot parse, failing closed ({exc})")
        return
    for key in keys:
        if key.lower() in TRIPWIRES:
            rep.add(
                "forbidden-construct",
                rel,
                f"{TRIPWIRES[key.lower()]} (JSON key {key!r})",
            )
    if not terraform_json:
        return
    try:
        _check_json_config(rel, doc, rep, declared, used)
    except ParseError as exc:
        rep.add("parse", rel, f"unexpected JSON shape, failing closed ({exc})")


def _check_json_config(
    rel: str,
    doc: dict[str, Any],
    rep: Report,
    declared: set[tuple[str, str]],
    used: set[str],
) -> None:
    for key, value in doc.items():
        if key not in ALLOWED_TOP_LEVEL:
            rep.add("structure", rel, f"top-level key {key!r} is not allowed")
        elif key == "terraform":
            for body in _dicts(value):
                for tkey, tval in body.items():
                    if tkey not in ALLOWED_JSON_TERRAFORM_KEYS:
                        rep.add(
                            "structure", rel, f"terraform key {tkey!r} is not allowed"
                        )
                    elif tkey == "required_providers":
                        for providers in _dicts(tval):
                            for pname, pval in providers.items():
                                source = f"hashicorp/{pname}"
                                if isinstance(pval, dict) and isinstance(
                                    pval.get("source"), str
                                ):
                                    source = pval["source"]
                                elif not isinstance(pval, str | dict):
                                    rep.add(
                                        "provider-set",
                                        rel,
                                        f"{pname}: unrecognized value",
                                    )
                                declared.add((pname, source))
        elif key == "provider":
            for body in _dicts(value):
                for pname in body:
                    if pname not in ALLOWED_PROVIDER_NAMES:
                        rep.add(
                            "provider-set",
                            rel,
                            f"provider {pname!r} is not in the allowed set",
                        )
                    else:
                        used.add(pname)
        elif key in ("resource", "data"):
            for body in _dicts(value):
                for rtype, instances in body.items():
                    prefix = rtype.split("_", 1)[0]
                    if key == "data" and rtype not in ALLOWED_DATA_TYPES:
                        rep.add(
                            "data-source",
                            rel,
                            f"data source {rtype!r} is not in the allowed set",
                        )
                    if prefix not in ALLOWED_PROVIDER_NAMES or "_" not in rtype:
                        rep.add(
                            "provider-set",
                            rel,
                            f"{key} type {rtype!r} needs another provider",
                        )
                    else:
                        used.add(prefix)
                    for inst in _dicts(instances):
                        for ibody in inst.values():
                            for b in _dicts(ibody):
                                sel = b.get("provider")
                                if (
                                    sel is not None
                                    and str(sel).split(".")[0] != "google"
                                ):
                                    rep.add(
                                        "provider-set",
                                        rel,
                                        "provider other than google selected",
                                    )


# ---------------------------- file system rules ------------------------------


def scan_tree(root: Path, rep: Report) -> None:
    rel_root = BOOTSTRAP_REL
    if root.is_symlink():
        rep.add("symlink", rel_root, "infra/bootstrap is a symbolic link")
        return
    if not root.is_dir():
        rep.add("structure", rel_root, "directory not found")
        return
    declared: set[tuple[str, str]] = set()
    used: set[str] = set()
    count = 0
    lock_seen = False
    tf_seen = False
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for entry in sorted(dirnames) + sorted(filenames):
            path = Path(dirpath) / entry
            rel = f"{rel_root}/{path.relative_to(root).as_posix()}"
            count += 1
            if count > MAX_FILES:
                rep.add("structure", rel_root, "too many files")
                return
            lower = entry.lower()
            if path.is_symlink():
                rep.add(
                    "symlink", rel, "symbolic links are not allowed in infra/bootstrap"
                )
                continue
            parts = {p.lower() for p in path.relative_to(root).parts}
            if parts & FORBIDDEN_COMPONENTS:
                rep.add(
                    "committed-content", rel, ".terraform content must not be present"
                )
            if lower.startswith("terraform.tfvars"):
                rep.add("tfvars", rel, "terraform.tfvars* is auto-loaded")
            if ".auto.tfvars" in lower:
                rep.add("tfvars", rel, "*.auto.tfvars* is auto-loaded")
            if lower.endswith("override.tf") or lower.endswith("override.tf.json"):
                rep.add("override", rel, "override files are not allowed")
            if lower in RC_NAMES:
                rep.add("cli-config", rel, "Terraform CLI configuration file")
            if path.is_dir():
                continue
            if not path.is_file():
                rep.add("structure", rel, "not a regular file")
                continue
            is_lock = lower == LOCK_NAME
            is_tf = lower.endswith(".tf")
            is_tfjson = lower.endswith(".tf.json")
            is_test_hcl = lower.endswith(".tftest.hcl")
            is_test_json = lower.endswith(".tftest.json")
            if not (is_lock or is_tf or is_tfjson or is_test_hcl or is_test_json):
                continue
            if path.stat().st_size > MAX_FILE_BYTES:
                rep.add("parse", rel, "file too large, failing closed")
                continue
            try:
                text = path.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                rep.add("parse", rel, "not valid UTF-8, failing closed")
                continue
            if text.startswith("\ufeff"):
                rep.add("parse", rel, "byte order mark, failing closed")
                continue
            if is_lock:
                lock_seen = True
                check_lock(rel, text, rep)
            elif is_tf or is_test_hcl:
                tf_seen = tf_seen or is_tf
                check_hcl(rel, text, rep, declared, used, strict_top=is_tf)
            else:
                tf_seen = tf_seen or is_tfjson
                check_json(rel, text, rep, declared, used, terraform_json=is_tfjson)
    if not tf_seen:
        rep.add("structure", rel_root, "no Terraform files found")
    if not lock_seen:
        rep.add("provider-set", f"{rel_root}/{LOCK_NAME}", "lock file is missing")
    if declared != set(ALLOWED_PROVIDER_SOURCES):
        rep.add(
            "provider-set",
            rel_root,
            f"required_providers {sorted(declared)} differ from the allowed set",
        )
    if used - ALLOWED_PROVIDER_NAMES:
        rep.add(
            "provider-set",
            rel_root,
            f"providers in use {sorted(used)} differ from the allowed set",
        )


# --------------------------------- git ---------------------------------------


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    return env


def git(root: Path, *args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            ["git", "-C", str(root), *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            env=_git_env(),
            check=False,
            shell=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, f"git could not run: {type(exc).__name__}"
    return proc.returncode, proc.stdout


def object_id(root: Path, spec: str) -> str | None:
    rc, out = git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", spec)
    value = out.strip()
    return value if rc == 0 and COMMIT_PATTERN.fullmatch(value) else None


def blob_id(root: Path, path: str) -> tuple[str | None, str]:
    """Returns (blob id or None, status) where status is ok, absent or error."""
    rc, out = git(root, "ls-tree", "HEAD", "--", path)
    if rc != 0:
        return None, "error"
    lines = [x for x in out.split("\n") if x]
    if not lines:
        return None, "absent"
    m = re.fullmatch(
        r"(100644|100755) blob ([0-9a-f]{40})\t" + re.escape(path), lines[0]
    )
    if len(lines) != 1 or not m:
        return None, "error"
    return m.group(2), "ok"


# ------------------------------ guard tests ----------------------------------


def run_guard_tests(root: Path) -> tuple[bool, str]:
    if not (root / GUARD_TESTS_REL).is_file():
        return False, f"{GUARD_TESTS_REL} not found"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "--no-header",
        "-p",
        "no:cacheprovider",
        GUARD_TESTS_REL,
    ]
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            cmd,
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=GUARD_TESTS_TIMEOUT,
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"timed out after {GUARD_TESTS_TIMEOUT} seconds"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"could not run: {type(exc).__name__}"
    tail = [x for x in proc.stdout.strip().splitlines() if x][-1:] or ["(no output)"]
    return proc.returncode == 0, safe(tail[0])


# --------------------------------- main --------------------------------------


RUN_IDENTITY_VARS = ("GITHUB_WORKFLOW_SHA", "GITHUB_SHA")


def check_run_identity(expected: str, env: dict[str, str]) -> str | None:
    """Return None when the workflow, run and input commits are identical.

    Otherwise return a one-line failure message. Malformed values are never
    echoed; only well-formed 40 lowercase hex values are shown.
    """
    values = {name: env.get(name, "") for name in RUN_IDENTITY_VARS}
    values["expected_commit"] = expected
    bad = [n for n, v in values.items() if not COMMIT_PATTERN.fullmatch(v)]
    if bad:
        return (
            "FAIL [run-identity] must be exactly 40 lowercase hex characters, "
            f"but is empty, missing or malformed: {', '.join(bad)} (values not echoed)"
        )
    if len(set(values.values())) != 1:
        shown = ", ".join(f"{n}={v}" for n, v in values.items())
        return (
            "FAIL [run-identity] GITHUB_WORKFLOW_SHA, GITHUB_SHA and expected_commit "
            "must be identical: the running workflow file is not the one at the "
            f"approved commit ({shown})"
        )
    return None


def _main(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--expected-commit", required=True)
    parser.add_argument("--repo-root", default=str(REPO_ROOT))
    parser.add_argument("--require-workflow", action="store_true")
    parser.add_argument("--require-run-identity", action="store_true")
    parser.add_argument(
        "--skip-guard-tests",
        action="store_true",
        help="test fixtures only; the result then says the guard tests were skipped",
    )
    args = parser.parse_args(argv)
    root = Path(args.repo_root).resolve()

    print("Bootstrap preflight")
    expected: str = args.expected_commit
    if args.require_run_identity:
        problem = check_run_identity(expected, dict(os.environ))
        if problem is not None:
            print(problem)
            print("RESULT: FAIL")
            return 1
        print(
            "run identity: GITHUB_WORKFLOW_SHA, GITHUB_SHA and expected_commit "
            f"equal {expected}"
        )
    if not COMMIT_PATTERN.fullmatch(expected):
        print(
            "FAIL [expected-commit] must be exactly 40 lowercase hex characters "
            "(input not echoed)"
        )
        return 1
    head = object_id(root, "HEAD")
    if head is None:
        print(
            "FAIL [expected-commit] git rev-parse HEAD did not return a 40 hex commit"
        )
        return 1
    if head != expected:
        print(f"FAIL [expected-commit] HEAD is {head}, expected {expected}")
        return 1
    print(f"commit: HEAD equals expected_commit {head}")

    tree = object_id(root, f"HEAD:{BOOTSTRAP_REL}")
    blob, status = blob_id(root, WORKFLOW_REL)
    if tree is None or status == "error":
        print(
            "FAIL [audit-values] cannot read the tree or workflow object IDs from git"
        )
        return 1
    print(
        "AUDIT VALUES: informational only, NOT a control and never compared. "
        "The control is the"
    )
    print(
        "owner comparing the commit SHA on each approval prompt with the SHA "
        "recorded on issue #126."
    )
    print(f"  audit tree {BOOTSTRAP_REL}: {tree}")
    if blob is None:
        print(
            f"  audit blob {WORKFLOW_REL}: ABSENT (not committed yet; "
            "the workflow arrives in issue #135)"
        )
        if args.require_workflow:
            print(
                f"FAIL [workflow] {WORKFLOW_REL} is required "
                "(--require-workflow) and is absent"
            )
            return 1
    else:
        print(f"  audit blob {WORKFLOW_REL}: {blob}")

    rep = Report()
    scan_tree(root / BOOTSTRAP_REL, rep)
    if rep.violations:
        for v in rep.violations:
            print(f"FAIL {v}")
        print("guard unit tests: NOT RUN (static checks failed)")
        print("RESULT: FAIL")
        return 1
    print("static checks: passed")

    if args.skip_guard_tests:
        print("guard unit tests: SKIPPED (--skip-guard-tests, test fixtures only)")
        print("RESULT: PASS (guard tests skipped)")
        return 0
    ok, detail = run_guard_tests(root)
    if not ok:
        print(f"FAIL [guard-tests] {detail}")
        print("RESULT: FAIL")
        return 1
    print(f"guard unit tests: passed ({detail})")
    print("RESULT: PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Any unexpected error is a failure, never a pass."""
    try:
        return _main(argv)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed on anything unexpected
        print(f"FAIL [internal] unexpected {type(exc).__name__}, failing closed")
        print("RESULT: FAIL")
        return 1


if __name__ == "__main__":
    sys.exit(main())
