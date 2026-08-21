#!/usr/bin/env python3
"""Measure the line counts Section 7 reports, so they can be re-measured.

Section 7 carries a rule: if a number here changes, re-measure it, do not
adjust it by hand. That rule needs a defined method, and the section's
earlier figures did not have one recorded, which made them impossible to
reproduce and therefore impossible to correct honestly.

The method, stated so the paper can state it:

* **Physical lines** are `wc -l`, the number a reader gets by opening the
  file. Reported because it is checkable.
* **Code lines** exclude blank lines, comment-only lines, and the bodies of
  module, class, and function docstrings, found with `ast` rather than by
  guessing at quote characters.

Both are reported because this artifact is deliberately docstring-heavy: the
security reasoning lives next to the code that implements it, so a single
number would either overstate the system's size or hide its documentation.
An LoC claim that does not say which it counts is not a measurement.

Usage:
    python3 scripts/measure_loc.py [--json]
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

# Section 7's own grouping, so the prose and the script cannot drift.
GROUPS: dict[str, list[str]] = {
    "anchor clients": ["anchor.py", "ccf_anchor.py", "witness.py"],
    "object-store clients": ["store.py", "gcs_store.py"],
    "DCP integration": ["storage.py"],
    "asynchronous commit scheduler": ["async_commit.py"],
    "recovery protocol": ["recovery.py"],
    "parallel sealing pool": ["sealpool.py"],
    "commit pipeline": ["pipeline.py"],
    "manifests": ["manifest.py"],
    "cryptography": ["crypto.py"],
    "attestation": ["attestation.py"],
    "key release": ["keyrelease.py"],
}

EXERCISE_DIRS = ["sealpoint/tests", "sealpoint/bench", "sealpoint/adversarial"]


def _docstring_lines(tree: ast.AST) -> set[int]:
    """Line numbers occupied by module, class, and function docstrings."""
    out: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if (isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            out.update(range(first.lineno, (first.end_lineno or
                                            first.lineno) + 1))
    return out


def count(path: str) -> tuple[int, int]:
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    lines = text.splitlines()
    physical = len(lines)
    try:
        doc = _docstring_lines(ast.parse(text))
    except SyntaxError:
        doc = set()
    code = 0
    for i, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or i in doc:
            continue
        code += 1
    return physical, code


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    core_dir = os.path.join(ROOT, "sealpoint")
    named = {f for files in GROUPS.values() for f in files}
    present = {f for f in os.listdir(core_dir) if f.endswith(".py")
               and f != "__init__.py"}
    missing = present - named
    if missing:
        # Fail loudly rather than silently under-reporting the core: a new
        # module that nobody added to a group would otherwise vanish from
        # the total the paper prints.
        print(f"ERROR: security-core modules in no group: {sorted(missing)}",
              file=sys.stderr)
        return 2

    groups = {}
    core_physical = core_code = 0
    for name, files in GROUPS.items():
        p = c = 0
        per_file = {}
        for f in files:
            fp, fc = count(os.path.join(core_dir, f))
            per_file[f] = {"physical": fp, "code": fc}
            p += fp
            c += fc
        groups[name] = {"physical": p, "code": c, "files": per_file}
        core_physical += p
        core_code += c

    ex_physical = ex_code = 0
    for d in EXERCISE_DIRS:
        full = os.path.join(ROOT, d)
        for f in sorted(os.listdir(full)):
            if not f.endswith(".py"):
                continue
            fp, fc = count(os.path.join(full, f))
            ex_physical += fp
            ex_code += fc

    result = {
        "method": {
            "physical": "wc -l, every line in the file",
            "code": "excludes blank lines, comment-only lines, and module, "
                    "class, and function docstring bodies (located with ast)",
        },
        "security_core": {"physical": core_physical, "code": core_code,
                          "groups": groups},
        "exercised_by": {"physical": ex_physical, "code": ex_code,
                         "dirs": EXERCISE_DIRS},
        "ratio_physical": round(ex_physical / core_physical, 2),
        "ratio_code": round(ex_code / core_code, 2),
    }

    if args.json:
        print(json.dumps(result, indent=2))
        return 0

    print(f"{'group':<32}{'physical':>10}{'code':>8}")
    print("-" * 50)
    for name, g in sorted(groups.items(), key=lambda kv: -kv[1]["physical"]):
        print(f"{name:<32}{g['physical']:>10}{g['code']:>8}")
    print("-" * 50)
    print(f"{'SECURITY CORE':<32}{core_physical:>10}{core_code:>8}")
    print(f"{'tests, harness, benchmarks':<32}{ex_physical:>10}{ex_code:>8}")
    print(f"\nratio: {result['ratio_physical']}x physical, "
          f"{result['ratio_code']}x code")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
