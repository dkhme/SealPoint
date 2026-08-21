#!/usr/bin/env python3
"""Remove LaTeX em-dashes from the manuscript's prose. House style forbids them.

An earlier check for this reported zero violations. It had grepped for the
Unicode character U+2014, which does not appear in the source at all; the
violations are the LaTeX ligature `---`, and there were fifty-four of them. The
lesson is recorded here rather than in a commit message because the same mistake
is easy to repeat: search for what the file contains, not for what the rendered
page contains.

What this script does and does not touch:

* **Paired dashes** (`--- clause ---` inside one sentence) are a parenthetical,
  and are rewritten mechanically. If the enclosed clause contains a comma it
  becomes a parenthesis, because a comma pair around text that already has
  commas is ambiguous to read; otherwise it becomes a comma pair.
* **Unpaired dashes** are NOT rewritten. A lone `---` can stand for a colon, a
  comma, a semicolon, or a sentence break, and only the surrounding argument
  decides which. The script lists them and exits non-zero so that "the script
  ran" is never mistaken for "the file is clean".
* **Comment lines** are skipped, including the `% ------` rules used as visual
  separators in the TikZ figures.
* **Table cells** are skipped. A lone `---` in a numeric column means "no value"
  and is standard table typography, not prose.

Usage:
    dedash.py            report only
    dedash.py --apply    rewrite the paired cases in place
"""
from __future__ import annotations

import glob
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGETS = ["sections/*.tex", "figures/*.tex", "tables/*.tex"]

# A parenthetical: two dashes with no sentence end and no third dash between.
PAIRED = re.compile(r"\s*---\s*(?P<inner>(?:(?!---)[^.])*?)\s*---\s*")

# Unpaired dashes, each replacement chosen by reading the sentence. Recorded
# here rather than applied as free-form edits so that the style pass is one
# reviewable object, and so a future pass can see what was decided and why.
# A colon where the clause explains the one before it, a comma where it is an
# appositive, a semicolon where two independent clauses are being joined.
MANUAL: list[tuple[str, str, str]] = [
    ("sections/04_design_pipeline.tex",
     "authentication key\n--- a confidentiality break",
     "authentication key,\na confidentiality break"),
    ("sections/05_design_recovery.tex",
     "at\nonce --- which on Spot capacity",
     "at\nonce, which on Spot capacity"),
    ("sections/05_design_recovery.tex",
     "at that earlier moment --- a full\nrollback",
     "at that earlier moment: a full\nrollback"),
    # The dash was pure emphasis here; the sentence reads without any mark.
    ("sections/05_design_recovery.tex",
     "the membership epoch $\\epoch$ --- on every recovery",
     "the membership epoch $\\epoch$ on every recovery"),
    ("sections/05_design_recovery.tex",
     "in the Merkle root $\\merkleroot$ ---\na shard substituted",
     "in the Merkle root $\\merkleroot$:\na shard substituted"),
    ("sections/05_design_recovery.tex",
     "derives from the receipt's index --- the committed",
     "derives from the receipt's index: the committed"),
    ("sections/05_design_recovery.tex",
     "the expected image measurement --- the same",
     "the expected image measurement, the same"),
    ("sections/05_design_recovery.tex",
     "since the last commit --- the\nwindow",
     "since the last commit, the\nwindow"),
    ("sections/06_security_analysis.tex",
     "incarnation sealed\n--- as a whole, or not at all.",
     "incarnation sealed,\nas a whole or not at all."),
    ("sections/07_implementation.tex",
     "announce itself at commit time --- it\nwould surface",
     "announce itself at commit time: it\nwould surface"),
    ("sections/07_implementation.tex",
     "instead of adopting\nthe majority --- outvoting",
     "instead of adopting\nthe majority: outvoting"),
    ("sections/08_evaluation.tex",
     "isolates the price of\nG3 --- it performs",
     "isolates the price of\nG3: it performs"),
    ("sections/08_evaluation.tex",
     "while total wall-clock is\nunchanged --- asynchrony moves",
     "while total wall-clock is\nunchanged; asynchrony moves"),
    ("sections/09_related_work.tex",
     "size and composition --- and the empirical",
     "size and composition; and the empirical"),
    ("sections/10_discussion_conclusion.tex",
     "the expected loss is $\\tau/2$ --- two",
     "the expected loss is $\\tau/2$, two"),
    # Figure labels. A dash separating a label from its gloss becomes a comma
    # or a colon, matching how the other panels in the same figure are set.
    ("figures/fig1_lifecycle.tex",
     "$(H(\\manifest),\\tstep,\\epoch)$ --- \\emph{atomic commit point}",
     "$(H(\\manifest),\\tstep,\\epoch)$, \\emph{atomic commit point}"),
    ("figures/fig2_sequence.tex",
     "Panel A: Commit (two-phase) --- Algorithm~\\ref{alg:commit}",
     "Panel A: Commit (two-phase), Algorithm~\\ref{alg:commit}"),
    ("figures/fig2_sequence.tex",
     "Panel B: Recover and admit (after eviction) --- Algorithm~\\ref{alg:recover}",
     "Panel B: Recover and admit (after eviction), Algorithm~\\ref{alg:recover}"),
    ("figures/fig2_sequence.tex",
     "{\\textbf{REFUSE (halt)} --- missing shard",
     "{\\textbf{REFUSE (halt)}: missing shard"),
]


def is_skippable(line: str) -> bool:
    stripped = line.lstrip()
    if stripped.startswith("%"):
        return True
    # A table row whose dash sits alone in a cell.
    if "&" in line and re.search(r"&\s*---\s*(&|\\\\)", line):
        return True
    return False


def rewrite(text: str) -> tuple[str, int]:
    """Rewrite paired dashes over the whole file, so pairs may span lines."""
    # Protect skippable lines by masking them out of the match space.
    lines = text.split("\n")
    masked, holds = [], {}
    for i, line in enumerate(lines):
        if is_skippable(line):
            holds[i] = line
            masked.append(f"\x00HOLD{i}\x00")
        else:
            masked.append(line)
    body = "\n".join(masked)

    count = 0

    def sub(m: re.Match) -> str:
        nonlocal count
        inner = " ".join(m.group("inner").split())
        if not inner:
            return m.group(0)
        count += 1
        if "," in inner:
            return f" ({inner}) "
        return f", {inner}, "

    body = PAIRED.sub(sub, body)
    out = []
    for line in body.split("\n"):
        m = re.fullmatch(r"\x00HOLD(\d+)\x00", line)
        out.append(holds[int(m.group(1))] if m else line)
    return "\n".join(out), count


def unpaired(path: str, text: str) -> list[tuple[int, str]]:
    found = []
    for i, line in enumerate(text.split("\n"), 1):
        if is_skippable(line):
            continue
        if "---" in line:
            found.append((i, line.strip()))
    return found


def apply_manual(rel: str, text: str) -> tuple[str, int]:
    n = 0
    for path, old, new in MANUAL:
        if path != rel:
            continue
        if old in text:
            if text.count(old) != 1:
                raise SystemExit(f"{rel}: manual pattern is not unique: {old!r}")
            text = text.replace(old, new)
            n += 1
    return text, n


def rewrap(text: str, width: int = 79) -> str:
    """Reflow only the prose paragraphs this pass made over-long.

    Joining a two-line parenthetical onto one line leaves a 200-column line,
    which makes every later diff of that paragraph unreadable. Rewrapping the
    whole file would instead produce a diff touching paragraphs nobody edited,
    so this reflows a paragraph only if it now contains an over-long line.
    Paragraphs holding an environment, a table row, or a comment are left
    alone: their line breaks are meaningful.
    """
    paras = text.split("\n\n")
    out = []
    for para in paras:
        lines = para.split("\n")
        risky = any(t in para for t in ("\\begin", "\\end", "&", "\\\\", "%",
                                        "\\item", "\\node", "\\draw"))
        if risky or not any(len(l) > 95 for l in lines):
            out.append(para)
            continue
        indent = re.match(r"[ \t]*", lines[0]).group(0)
        words = " ".join(l.strip() for l in lines).split()
        wrapped, cur = [], indent
        for w in words:
            if cur.strip() and len(cur) + 1 + len(w) > width:
                wrapped.append(cur)
                cur = indent + w
            else:
                cur = (cur + " " + w) if cur.strip() else cur + w
        if cur.strip():
            wrapped.append(cur)
        out.append("\n".join(wrapped))
    return "\n\n".join(out)


def main() -> int:
    apply = "--apply" in sys.argv
    total_fixed, remaining = 0, []
    for pattern in TARGETS:
        for path in sorted(glob.glob(os.path.join(HERE, pattern))):
            rel = os.path.relpath(path, HERE)
            original = open(path).read()
            new, n = rewrite(original)
            new, m = apply_manual(rel, new)
            n += m
            if n and rel.startswith("sections/"):
                new = rewrap(new)
            if apply and n:
                with open(path, "w") as fh:
                    fh.write(new)
            total_fixed += n
            # Always report against the rewritten text, so a dry run's two
            # numbers describe the same hypothetical file.
            for ln, line in unpaired(path, new):
                remaining.append((os.path.relpath(path, HERE), ln, line))

    verb = "rewrote" if apply else "would rewrite"
    print(f"{verb} {total_fixed} em-dashes (paired rule plus reviewed table)")

    if remaining:
        print(f"\n{len(remaining)} line(s) still contain --- and need a human "
              f"choice of punctuation:")
        for path, ln, line in remaining:
            print(f"  {path}:{ln}: {line[:110]}")
        return 1
    print("no em-dashes remain")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
