#!/usr/bin/env python3
"""SealPoint pre-submission QA checks (PLAYBOOK.md Stage 5).

Run from the SealPoint/ directory:  python scripts/qa_check.py

Checks:
  1. every \\input{...} target in paper.tex and sections/*.tex exists
  2. every \\ref/\\eqref target has a matching \\label; labels never
     referenced are reported as orphans (informational)
  3. every \\cite key resolves to an entry in sections/references.bib;
     bib entries never cited are reported (informational)
  4. counts of [XX] placeholders, TODO markers, and [VERIFY] markers
Exit code 1 if any hard failure (missing input target, dangling ref,
unresolved cite key); 0 otherwise.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEX_FILES = [ROOT / "paper.tex"] + sorted((ROOT / "sections").glob("*.tex")) \
    + sorted((ROOT / "figures").glob("*.tex")) + sorted((ROOT / "tables").glob("*.tex"))
BIB = ROOT / "sections" / "references.bib"

def strip_comments(text: str) -> str:
    # remove LaTeX comments (unescaped % to end of line)
    return re.sub(r"(?<!\\)%.*", "", text)

def main() -> int:
    failures = 0
    texts = {}
    for f in TEX_FILES:
        if f.exists():
            texts[f] = strip_comments(f.read_text(encoding="utf-8", errors="replace"))

    # 1. \input targets
    for f, t in texts.items():
        for m in re.finditer(r"\\input\{([^}]+)\}", t):
            target = ROOT / (m.group(1) + ("" if m.group(1).endswith(".tex") else ".tex"))
            if not target.exists():
                print(f"FAIL input: {f.name} -> {m.group(1)} (missing)")
                failures += 1

    # 2. labels and refs
    labels, refs = set(), {}
    for f, t in texts.items():
        labels.update(re.findall(r"\\label\{([^}]+)\}", t))
        for m in re.finditer(r"\\(?:eq)?ref\{([^}]+)\}", t):
            refs.setdefault(m.group(1), set()).add(f.name)
    for r, where in sorted(refs.items()):
        if r not in labels:
            print(f"FAIL ref: {{{r}}} referenced in {', '.join(sorted(where))} but never labeled")
            failures += 1
    for l in sorted(labels - set(refs)):
        print(f"note orphan label (never referenced): {{{l}}}")

    # 3. citations vs bib
    bib_keys = set(re.findall(r"@\w+\{([^,\s]+)\s*,", BIB.read_text(encoding="utf-8", errors="replace"))) if BIB.exists() else set()
    cited = {}
    for f, t in texts.items():
        for m in re.finditer(r"\\cite\{([^}]+)\}", t):
            for key in (k.strip() for k in m.group(1).split(",")):
                cited.setdefault(key, set()).add(f.name)
    for key, where in sorted(cited.items()):
        if key not in bib_keys:
            print(f"FAIL cite: {{{key}}} cited in {', '.join(sorted(where))} but absent from references.bib")
            failures += 1
    for key in sorted(bib_keys - set(cited)):
        print(f"note uncited bib entry: {{{key}}}")

    # 4. placeholder counts (raw text, comments included on purpose)
    for f in TEX_FILES:
        if not f.exists():
            continue
        raw = f.read_text(encoding="utf-8", errors="replace")
        xx, todo, verify = raw.count("[XX]"), raw.count("TODO"), raw.count("[VERIFY")
        if xx or todo or verify:
            print(f"note placeholders in {f.name}: [XX]={xx} TODO={todo} [VERIFY]={verify}")

    print(f"\n{'FAILED' if failures else 'OK'}: {failures} hard failure(s) across {len(texts)} files")
    return 1 if failures else 0

if __name__ == "__main__":
    sys.exit(main())
