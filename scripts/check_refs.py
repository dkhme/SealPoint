#!/usr/bin/env python3
"""Static consistency check over the LaTeX sources, for a machine with no TeX.

This is not a substitute for compiling. It catches the classes of error that
break a build or silently produce "??" in the PDF, which is most of what goes
wrong when several sections are edited independently:

  * a \\ref whose \\label does not exist anywhere
  * a \\label defined twice, which makes every reference to it ambiguous
  * an \\input naming a file that is not there
  * a \\cite key absent from references.bib, which renders as "??"
  * a bib entry with no author, which this venue's style renders as "??"
  * unbalanced \\begin and \\end for the float and list environments
  * a label that nothing ever references, reported separately because it is
    untidy rather than wrong

Exit status is nonzero if anything in the first six categories fires, so this
can gate a commit. Usage: check_refs.py [ROOT]
"""
from __future__ import annotations

import os
import re
import sys
from collections import Counter, defaultdict

# Commands are matched with a leading backslash and a braced argument. Comment
# lines are stripped first: a commented-out \label is not a label, and several
# section headers in this project carry example syntax inside comments.
_COMMENT = re.compile(r"(?<!\\)%.*$")
_LABEL = re.compile(r"\\label\{([^}]*)\}")
_REF = re.compile(r"\\(?:ref|autoref|eqref|Cref|cref)\{([^}]*)\}")
_INPUT = re.compile(r"\\(?:input|include)\{([^}]*)\}")
_CITE = re.compile(r"\\cite[tp]?\*?(?:\[[^\]]*\])*\{([^}]*)\}")
_BEGIN = re.compile(r"\\begin\{([^}]*)\}")
_END = re.compile(r"\\end\{([^}]*)\}")
_BIBKEY = re.compile(r"^\s*@\w+\s*\{\s*([^,\s]+)", re.MULTILINE)

TRACKED_ENVS = {"table", "table*", "figure", "figure*", "tabular", "algorithm",
                "algorithmic", "itemize", "enumerate", "equation", "align"}


def _strip(text: str) -> str:
    return "\n".join(_COMMENT.sub("", ln) for ln in text.splitlines())


def _texfiles(root: str) -> list[str]:
    out = []
    for base, _dirs, files in os.walk(root):
        # .claude holds git worktrees carrying copies of this paper and of a
        # sibling one, so walking it reports every label as a duplicate.
        if any(p in base for p in (".git", ".claude", "latex_style",
                                   "related-works", "node_modules")):
            continue
        for f in sorted(files):
            if f.endswith(".tex"):
                out.append(os.path.join(base, f))
    return out


def main() -> int:
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    files = _texfiles(root)
    if not files:
        print(f"no .tex files under {root}")
        return 2

    labels: dict[str, list[str]] = defaultdict(list)
    refs: dict[str, list[str]] = defaultdict(list)
    cites: dict[str, list[str]] = defaultdict(list)
    inputs: list[tuple[str, str]] = []
    env_problems: list[str] = []

    for path in files:
        body = _strip(open(path, encoding="utf-8", errors="replace").read())
        rel = os.path.relpath(path, root)
        for m in _LABEL.finditer(body):
            labels[m.group(1)].append(rel)
        for m in _REF.finditer(body):
            refs[m.group(1)].append(rel)
        for m in _CITE.finditer(body):
            for key in m.group(1).split(","):
                key = key.strip()
                if key:
                    cites[key].append(rel)
        for m in _INPUT.finditer(body):
            inputs.append((rel, m.group(1)))
        opened = Counter(m.group(1) for m in _BEGIN.finditer(body))
        closed = Counter(m.group(1) for m in _END.finditer(body))
        for env in (set(opened) | set(closed)) & TRACKED_ENVS:
            if opened[env] != closed[env]:
                env_problems.append(
                    f"{rel}: {env} opened {opened[env]} times, "
                    f"closed {closed[env]} times")

    bib_keys: set[str] = set()
    no_author: list[str] = []
    for base, _dirs, fs in os.walk(root):
        if any(x in base for x in (".git", ".claude")):
            continue
        for f in fs:
            if not f.endswith(".bib"):
                continue
            raw = open(os.path.join(base, f), encoding="utf-8",
                       errors="replace").read()
            bib_keys |= set(_BIBKEY.findall(raw))
            # Split on entry boundaries to test each for an author field.
            for chunk in re.split(r"\n(?=@)", raw):
                km = _BIBKEY.search(chunk)
                if km and not re.search(r"\bauthor\s*=", chunk, re.I):
                    no_author.append(km.group(1))

    errors = 0

    def report(title: str, items, fatal: bool = True) -> None:
        nonlocal errors
        items = list(items)
        if not items:
            return
        if fatal:
            errors += len(items)
        print(f"\n{'ERROR' if fatal else 'note '}: {title} ({len(items)})")
        for it in items[:40]:
            print(f"    {it}")
        if len(items) > 40:
            print(f"    ... and {len(items) - 40} more")

    report("reference to a label that does not exist",
           (f"\\ref{{{k}}} in {', '.join(sorted(set(v)))}"
            for k, v in sorted(refs.items()) if k not in labels))
    report("label defined more than once",
           (f"{k} in {', '.join(v)}"
            for k, v in sorted(labels.items()) if len(v) > 1))
    report("input names a file that is not present",
           (f"{src} inputs {tgt}" for src, tgt in inputs
            if not os.path.exists(os.path.join(root, tgt))
            and not os.path.exists(os.path.join(root, tgt + ".tex"))))
    report("cite key absent from any .bib",
           (f"{k} in {', '.join(sorted(set(v)))}"
            for k, v in sorted(cites.items()) if k not in bib_keys))
    report("bib entry with no author field, renders as ??",
           sorted(set(no_author)))
    report("unbalanced environment", env_problems)
    report("label never referenced",
           (f"{k} ({v[0]})" for k, v in sorted(labels.items())
            if k not in refs), fatal=False)

    print(f"\n{len(files)} tex files, {len(labels)} labels, {len(refs)} "
          f"referenced, {len(cites)} cite keys, {len(bib_keys)} bib entries")
    print("FAIL" if errors else "OK")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
