#!/usr/bin/env python3
"""Prose word count per section, and the page estimate that follows from it.

Why this is a script and not a `wc -w`. The manuscript's length was counted
twice by hand during drafting and the two counts disagreed by seven percent,
because one of them let `~` glue two words together and neither said what it did
with macros, comments, math, or captions. A length budget that cannot be
reproduced cannot be enforced, and this paper has a real length problem: at the
time of writing it renders above the 22 to 35 single-column pages typical of
the target journal.

The method, stated so a disagreement can be settled by pointing at it:

* LaTeX comments are removed first, including trailing ones, but a `\\%` escape
  is not a comment and survives.
* `~` and `\\,` are word separators, not letters. This is the bug that made the
  two hand counts differ.
* A macro's NAME is not a word; its visible argument usually is. `\\texttt{foo}`
  and `\\emph{foo}` contribute `foo`; `\\ref{sec:x}` and `\\cite{y}` contribute
  one placeholder word each, because that is roughly what they set on the page.
* Inline math counts as one word per `$...$` group. Display math is excluded,
  since it is priced as vertical space rather than as prose.
* Captions and float bodies are counted SEPARATELY, not folded into the prose
  total, because they do not compress the same way and conflating them hides
  which of the two is the problem.

Page estimate. A two-column Wiley USG page holds roughly 900 words of body prose
once running heads, float space, and the bibliography are allowed for. Springer
`sn-jnl` is SINGLE column by default and holds roughly 500, so the same prose
renders across nearly twice the pages. The venue moved to Discover Computing on
2026-08-01, which makes 500 the default here; pass --words-per-page to override.

Both divisors are estimates and are printed as such. Treat the ordering of
sections as solid and the page number as indicative. Once the Springer template
lands, stop estimating: compile and count.

Usage:
    python3 scripts/wordcount.py [--json] [--budget N] [--words-per-page N]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Springer sn-jnl, single column. Was 900 for Wiley two-column USG.
WORDS_PER_PAGE = 500

# Macros whose argument is visible prose and should be counted.
TRANSPARENT = ("emph", "textbf", "textit", "texttt", "text", "mbox",
               "underline", "footnote", "caption", "title", "abstract",
               "section", "subsection", "subsubsection", "paragraph")
# Macros that set roughly one word on the page regardless of their argument.
ONE_WORD = ("ref", "eqref", "cite", "citep", "citet", "autoref", "Cref", "cref")


def strip_comments(text: str) -> str:
    out = []
    for line in text.split("\n"):
        cut = None
        for i, ch in enumerate(line):
            if ch == "%" and (i == 0 or line[i - 1] != "\\"):
                cut = i
                break
        out.append(line if cut is None else line[:cut])
    return "\n".join(out)


def split_floats(text: str) -> tuple[str, str]:
    """Return (prose, float_text). Floats are figure/table/algorithm bodies."""
    floats = []

    def take(m):
        floats.append(m.group(0))
        return " "

    pattern = re.compile(
        r"\\begin\{(figure|table|algorithm|figure\*|table\*)\}.*?"
        r"\\end\{\1\}", re.S)
    prose = pattern.sub(take, text)
    return prose, "\n".join(floats)


def count(text: str) -> int:
    text = re.sub(r"\\begin\{(equation|align|gather|displaymath)\*?\}.*?"
                  r"\\end\{\1\*?\}", " ", text, flags=re.S)
    text = re.sub(r"\\\[.*?\\\]", " ", text, flags=re.S)
    text = re.sub(r"\$[^$]*\$", " MATH ", text)
    for name in ONE_WORD:
        text = re.sub(r"\\" + name + r"\s*\{[^}]*\}", " REF ", text)
    for name in TRANSPARENT:
        # Repeat to handle one level of nesting.
        for _ in range(3):
            text = re.sub(r"\\" + name + r"\s*\{([^{}]*)\}", r" \1 ", text)
    text = re.sub(r"\\[a-zA-Z]+\*?", " ", text)   # remaining macro names
    text = text.replace("\\%", "%").replace("~", " ")
    text = re.sub(r"[{}\\]", " ", text)
    return len([w for w in text.split() if any(c.isalnum() for c in w)])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--budget", type=int, default=None,
                    help="target prose words; prints the overage per section")
    ap.add_argument("--words-per-page", type=int, default=WORDS_PER_PAGE,
                    help="layout divisor: 500 single-column sn-jnl (default), "
                         "900 two-column Wiley USG")
    args = ap.parse_args()
    per_page = args.words_per_page

    rows = []
    for path in sorted(glob.glob(os.path.join(HERE, "sections", "*.tex"))):
        raw = strip_comments(open(path).read())
        prose_text, float_text = split_floats(raw)
        prose, floats = count(prose_text), count(float_text)
        rows.append({"file": os.path.basename(path), "prose": prose,
                     "floats": floats})

    # Standalone floats live in their own directories and are \input at point
    # of use, so they are not inside a sections/ file and must be added here.
    caption_words = 0
    for sub in ("figures", "tables"):
        for path in sorted(glob.glob(os.path.join(HERE, sub, "*.tex"))):
            caption_words += count(strip_comments(open(path).read()))

    total_prose = sum(r["prose"] for r in rows)
    total_floats = sum(r["floats"] for r in rows) + caption_words
    pages = total_prose / per_page

    if args.json:
        print(json.dumps({"sections": rows, "standalone_float_words": caption_words,
                          "total_prose": total_prose, "total_float": total_floats,
                          "words_per_page_assumed": per_page,
                          "estimated_body_pages": pages}, indent=1))
        return 0

    print(f"{'file':<32}{'prose':>8}{'floats':>8}{'pages':>8}")
    for r in rows:
        print(f"{r['file']:<32}{r['prose']:>8}{r['floats']:>8}"
              f"{r['prose'] / per_page:>8.1f}")
    print(f"{'standalone figures/ tables/':<32}{'':>8}{caption_words:>8}")
    print(f"{'-' * 56}")
    print(f"{'TOTAL':<32}{total_prose:>8}{total_floats:>8}{pages:>8.1f}")
    layout = "single-column sn-jnl" if per_page <= 600 else "two-column USG"
    print(f"\nBody prose is about {pages:.0f} pages at {per_page} words per "
          f"{layout} page, before floats and references. ESTIMATE: once the "
          f"template lands, compile and count instead.")

    if args.budget:
        over = total_prose - args.budget
        print(f"Budget {args.budget}: {'over' if over > 0 else 'under'} by "
              f"{abs(over)} words.")
        if over > 0:
            print("\nProportional share of the cut, if taken evenly:")
            for r in sorted(rows, key=lambda x: -x["prose"]):
                share = over * r["prose"] / total_prose
                if share >= 50:
                    print(f"  {r['file']:<30}{share:>7.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
