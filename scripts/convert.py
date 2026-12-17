

from __future__ import annotations

import argparse
import datetime as dt
import functools
import json
import re
import shutil
import subprocess
import sys
import tempfile
from html import escape, unescape
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
LATEX_DIR = ROOT / "latex"
CONTENT_DIR = ROOT / "content"
FILES_DIR = ROOT / "static" / "files"

# The two sections of math pages, one per language: latex/<folder>/ is published under /<section>/.
TYPES = {
    "english": "english",
    "hebrew": "hebrew",
}
# What each folder, and its section, was called while the pages were sorted by kind. Git history still
# knows the pages by these names, and every address under them leads to the page under the new name.
OLD_NAMES = {
    "english": "proofs",
    "hebrew": "summaries",
}


DEFAULT_THEOREM_NAMES = {
    "theoremname": "Theorem",
    "lemmaname": "Lemma",
    "corollaryname": "Corollary",
    "propositionname": "Proposition",
    "conjecturename": "Conjecture",
    "definitionname": "Definition",
    "examplename": "Example",
    "problemname": "Problem",
    "exercisename": "Exercise",
    "solutionname": "Solution",
    "remarkname": "Remark",
    "claimname": "Claim",
    "factname": "Fact",
    "notationname": "Notation",
    "casename": "Case",
    "axiomname": "Axiom",
    "criterionname": "Criterion",
    "algorithmname": "Algorithm",
    "questionname": "Question",
    "summaryname": "Summary",
    "acknowledgementname": "Acknowledgement",
    "conclusionname": "Conclusion",
    "assumptionname": "Assumption",
    "propname": "Proposition",
}

# The kinds of a page are the letters that end its file name: 2026-11-23-definite-integral-questions-type-e.tex
# is a page of exercises, and -type-se is both a summary and exercises. The ending is not part of the address.
# A kind with no letter yet (a sample exam) gets its line here.
KIND_LETTERS = {
    "s": "summary",
    "e": "exercise",
    "q": "quiz",
    "p": "proof",
}
TYPE_RE = re.compile(r"-type-([a-z]+)$", re.I)
KIND_HELP = ("end the name with -type- and the letters of its kinds, for example -type-s or -type-se: "
             + ", ".join(f"{letter} {kind}" for letter, kind in KIND_LETTERS.items()))

SUMMARY_CHARS = 220
COVER = "_index.tex"  # cover page of a summary kept as one .tex per lecture in the same folder


def read_tex(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")

HEBREW_RE = re.compile(r"\\documentclass\[[^\]]*hebrew[^\]]*\]|\\usepackage\[[^\]]*hebrew[^\]]*\]\{babel\}|\\setmainlanguage\{hebrew\}")
MATH_ENVS = ("align", "align*", "equation", "equation*", "gather", "gather*", "multline", "multline*", "eqnarray", "eqnarray*", "displaymath")


def brace_arg(s: str, i: int) -> int:
    depth = 0
    j = i
    while j < len(s):
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return -1


def rewrap(tex: str, macro: str, lang: str) -> str:
    out = []
    i = 0
    pat = "\\" + macro + "{"
    while True:
        k = tex.find(pat, i)
        if k < 0 or (k > 0 and tex[k - 1] == "\\"):
            if k < 0:
                out.append(tex[i:])
                break
            out.append(tex[i:k + 1])
            i = k + 1
            continue
        end = brace_arg(tex, k + len(pat) - 1)
        if end < 0:
            out.append(tex[i:])
            break
        out.append(tex[i:k])
        out.append("\\foreignlanguage{%s}{%s}" % (lang, tex[k + len(pat):end]))
        i = end + 1
    return "".join(out)


def wrap_macro(tex: str, macro: str, env: str) -> str:
    out = []
    i = 0
    pat = "\\" + macro + "{"
    while True:
        k = tex.find(pat, i)
        if k < 0:
            out.append(tex[i:])
            break
        end = brace_arg(tex, k + len(pat) - 1)
        if end < 0:
            out.append(tex[i:])
            break
        out.append(tex[i:k])
        out.append("\\begin{%s}%s\\end{%s}" % (env, tex[k + len(pat):end], env))
        i = end + 1
    return "".join(out)


WRAP_MARK = "::wrap-"
WRAP_SIDE = {"r": "right", "R": "right", "o": "right", "O": "right",
             "l": "left", "L": "left", "i": "left", "I": "left"}
WRAPFIG_RE = re.compile(
    r"\\begin\{(wrapfigure|wraptable|wrapfloat)\}"
    r"(?:\[[^\]]*\])?"
    r"(?:\{(?:figure|table)\})?"
    r"\{\s*([rRlLioIO])\s*\}"
    r"(?:\[[^\]]*\])?"
    r"\{[^{}]*\}"
    r"(.*?)\\end\{\1\}",
    re.S,
)
INCLUDEGRAPHICS_RE = re.compile(r"(\\includegraphics(?:\[[^\]]*\])?\{)([^{}]*?)(\})")


def dewrapfig(tex: str) -> str:
    """pandoc ignores wrapfigure. Drop the wrapper, tag the image with its side."""
    def repl(m: re.Match) -> str:
        side = WRAP_SIDE.get(m.group(2), "right")
        inner = m.group(3)
        inner = re.sub(r"\\(centering|small|footnotesize)\b", "", inner)
        inner = INCLUDEGRAPHICS_RE.sub(
            lambda g: g.group(1) + g.group(2) + WRAP_MARK + side + g.group(3), inner, count=1)
        return inner
    return WRAPFIG_RE.sub(repl, tex)


def unbox(tex: str) -> str:
    tex = wrap_macro(tex, "fbox", "boxed")
    tex = wrap_macro(tex, "centerline", "center")
    return tex


MARGIN_MARK = "marginnote"


def margin_notes(tex: str) -> str:
    """pandoc drops \\marginpar. Keep the note as a marked span; postprocess makes it a side note."""
    out = []
    i = 0
    for m in re.finditer(r"\\marginpar\s*(?:\[[^\]]*\])?\s*(?=\{)", tex):
        if m.start() < i:
            continue
        end = brace_arg(tex, m.end())
        if end < 0:
            break
        out.append(tex[i:m.start()])
        out.append("\\textcolor{%s}{%s}" % (MARGIN_MARK, tex[m.end() + 1:end]))
        i = end + 1
    out.append(tex[i:])
    return "".join(out)


def keep_layout(tex: str) -> str:
    """Layout pandoc gets wrong: abstracts (moved to metadata), a \\\\ that ends a paragraph (an empty line
    in LaTeX; pandoc swallows the paragraph break while looking for an optional [length]) and paragraphs
    pushed to the end with \\hfill."""
    head, sep, body = tex.partition("\\begin{document}")
    if not sep:
        return tex
    body = re.sub(r"\\(begin|end)\{abstract\}", r"\\\1{abstractbox}", body)
    body = re.sub(r"\\tableofcontents(?:\{\})?", r"\\begin{tocmark}\\end{tocmark}", body)
    body = re.sub(r"\\\\\*?[ \t]*\n(?:[ \t]*\n)+", "\n\n\\\\begin{blankline}\\\\end{blankline}\n\n", body)
    body = re.sub(r"(\n[ \t]*\n)[ \t]*\\(?:hfill|hspace\*?\{\\fill\})(?:\{\})?[ \t]*(\S.*?)(?=\n[ \t]*\n|\\end\{document\})",
                  r"\1\\begin{flushright}\n\2\n\\end{flushright}", body, flags=re.S)
    return head + sep + body


def abstract_name(tex: str) -> str:
    m = re.search(r"\\(?:renewcommand|providecommand)\*?\{?\\abstractname\}?\{([^{}]*)\}", tex)
    if m:
        return m.group(1).strip()
    return "תקציר" if is_hebrew(tex) else "Abstract"


def toc_name(tex: str) -> str:
    m = re.search(r"\\(?:renewcommand|providecommand)\*?\{?\\contentsname\}?\{([^{}]*)\}", tex)
    if m:
        return m.group(1).strip()
    return "תוכן עניינים" if is_hebrew(tex) else "Contents"


TOC_MARK_RE = re.compile(r'<div class="tocmark">\s*</div>\n?')


def toggle_words(lang: str) -> tuple[str, str]:
    """Expand all / Collapse all as worded in data/text.yaml (parts; a language's own block wins, as in the templates)."""
    path = ROOT / "data" / "text.yaml"
    base, own, block, sub = {}, {}, False, ""
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        key, _, val = line.strip().partition(":")
        val = val.strip().strip("'\"")
        if indent == 0:
            block, sub = key == "parts", ""
        elif block and indent == 2:
            sub = "" if val else key
            if val:
                base[key] = val
        elif block and sub and sub == lang and val:
            own[key] = val
    words = {**base, **own}
    return words.get("expand_all", ""), words.get("collapse_all", "")


def place_toc(html: str, name: str, lang: str = "") -> str:
    """pandoc drops \\tableofcontents. Put a linked list of the page's headings where it was:
    the four top heading levels on the page (part to subsubsection, as in LaTeX). A top heading
    with headings under it is a row that opens to show them; any other heading is a plain link.
    When there are rows to open, the label line also carries the Expand all button."""
    from html import escape
    items = toc_of(html, max_level=6)
    if not items:
        return TOC_MARK_RE.sub("", html)
    depth = {lvl: i for i, lvl in enumerate(sorted({t["level"] for t in items}))}
    shown = [t for t in items if depth[t["level"]] < 4]

    def link(t: dict, part: bool = False) -> str:
        cls = ' class="part-link"' if part else ""
        return f'<a{cls} href="#{escape(t["id"])}">{escape(t["text"])}</a>'

    rows, i = [], 0
    while i < len(shown):
        t, j = shown[i], i + 1
        if depth[t["level"]] == 0:
            while j < len(shown) and depth[shown[j]["level"]] > 0:
                j += 1
        if j > i + 1:
            subs = "".join(f'<li class="toc-l{depth[u["level"]] + 2}">{link(u)}</li>' for u in shown[i + 1:j])
            rows.append(f'<li><details class="part"><summary>{link(t, True)}</summary>'
                        f'<ol class="compact-list">{subs}</ol></details></li>')
        else:
            rows.append(f'<li class="toc-row">{link(t)}</li>')
        i = j
    expand, collapse = toggle_words(lang)
    toggle = ""
    if expand and collapse and any(r.startswith("<li><details") for r in rows):
        toggle = (f'<button type="button" class="parts-toggle" data-expand="{escape(expand)}" '
                  f'data-collapse="{escape(collapse)}" hidden>{escape(expand)}</button>')
    nav = (f'<nav class="page-toc parts">\n<div class="page-toc-head"><p class="page-toc-title">{escape(name)}</p>{toggle}</div>\n'
           f'<ol class="parts-list folders">{"".join(rows)}</ol>\n</nav>\n')
    return TOC_MARK_RE.sub(lambda m: nav, html, count=1)


def label_abstract(html: str, name: str) -> str:
    from html import escape
    head = f'<div class="abstract">\n<p class="abstract-title">{escape(name)}</p>'
    return html.replace('<div class="abstractbox">', head)


def proof_name(tex: str) -> str:
    m = re.search(r"\\(?:renewcommand|providecommand)\*?\{?\\proofname\}?\{([^{}]*)\}", tex)
    if m:
        return m.group(1).strip()
    return "הוכחה" if is_hebrew(tex) else "Proof"


def label_proofs(html: str, name: str) -> str:
    """pandoc always labels a proof "Proof"; use the document's name for it, as LaTeX does."""
    from html import escape
    return re.sub(r'(<div class="proof">\s*<p>)<em>Proof\.</em>', lambda m: f"{m.group(1)}<em>{escape(name)}.</em>", html)


TABULAR_RE = re.compile(r"\\begin\{tabular\*?\}(?:\{[^{}]*\})?\s*(?:\[[^\]]*\])?\s*\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}(.*?)\\end\{tabular\*?\}", re.S)


def column_rules(spec: str) -> set[int]:
    """Column boundaries with a vertical rule in a tabular spec: 0 is before the first column, n after the n-th."""
    rules: set[int] = set()
    cols = 0
    i = 0
    while i < len(spec):
        c = spec[i]
        if c == "|":
            rules.add(cols)
        elif c in "lcrX":
            cols += 1
        elif c in "pmb":
            cols += 1
            if spec.startswith("{", i + 1):
                i = brace_arg(spec, i + 1)
        elif c in "><@!" and spec.startswith("{", i + 1):
            i = brace_arg(spec, i + 1)
        if i < 0:
            break
        i += 1
    if cols in rules:
        rules.discard(cols)
        rules.add(-1)
    return rules


def row_lines(rows: str) -> list[str]:
    """Classes for the \\hline rules: above the table, between body rows (the one under the first row is
    the header line, always drawn) and below the table."""
    segs = [s.strip() for s in re.split(r"\\\\|\\tabularnewline", rows)]
    cls = []
    if segs[0].startswith("\\hline"):
        cls.append("hl-top")
    if any(s.startswith("\\hline") and s[len("\\hline"):].strip() for s in segs[2:]):
        cls.append("hl-rows")
    if len(segs) > 1 and segs[-1].startswith("\\hline"):
        cls.append("hl-bottom")
    return cls


def rule_tables(html: str, tex: str) -> str:
    """pandoc keeps no rules from a tabular. Tag each table with its vertical rules and, when it has
    \\hline between body rows, with row lines; the stylesheet draws them."""
    it = iter(TABULAR_RE.findall(tex))

    def repl(m: re.Match) -> str:
        spec = next(it, None)
        if spec is None:
            return m.group(0)
        cls = sorted("vr-end" if r < 0 else f"vr-{r}" for r in column_rules(spec[0])) + row_lines(spec[1])
        return f'<table class="{" ".join(cls)}"{m.group(1)}>' if cls else m.group(0)

    return re.sub(r"<table\b([^>]*)>", repl, html)


def bidi(tex: str) -> str:
    tex = rewrap(tex, "L", "english")
    tex = rewrap(tex, "R", "hebrew")
    tex = re.sub(r"\\beginL\s*(.*?)\\endL", lambda m: "\\foreignlanguage{english}{%s}" % m.group(1), tex, flags=re.S)
    tex = re.sub(r"\\beginR\s*(.*?)\\endR", lambda m: "\\foreignlanguage{hebrew}{%s}" % m.group(1), tex, flags=re.S)
    tex = re.sub(r"\\detokenize\{([^}]*)\}", r"\1", tex)
    return tex


def unmirror(tex: str) -> str:
    head, sep, body = tex.partition("\\begin{document}")
    if not sep:
        return tex
    out = []
    i = 0
    n = len(body)
    math = 0
    ltr: list[int] = []
    depth = 0
    while i < n:
        c = body[i]
        if c == "\\":
            m = re.match(r"\\(begin|end)\{([^}]*)\}", body[i:])
            if m:
                if m.group(2) in MATH_ENVS:
                    math += 1 if m.group(1) == "begin" else -1
                out.append(m.group(0))
                i += len(m.group(0))
                continue
            if body.startswith("\\foreignlanguage{english}{", i):
                out.append("\\foreignlanguage{english}{")
                i += len("\\foreignlanguage{english}{")
                depth += 1
                ltr.append(depth)
                continue
            if body.startswith("\\[", i) or body.startswith("\\(", i):
                math += 1
                out.append(body[i:i + 2]); i += 2
                continue
            if body.startswith("\\]", i) or body.startswith("\\)", i):
                math = max(0, math - 1)
                out.append(body[i:i + 2]); i += 2
                continue
            out.append(body[i:i + 2]); i += 2
            continue
        if c == "$":
            if body.startswith("$$", i):
                out.append("$$"); i += 2
            else:
                out.append("$"); i += 1
            math = 0 if math else 1
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if ltr and ltr[-1] == depth:
                ltr.pop()
            depth -= 1
        if not math and not ltr:
            if c == "(":
                c = ")"
            elif c == ")":
                c = "("
            elif c == "[" and body[i - 1:i] == "{" and body[i + 1:i + 2] == "}":
                c = "]"
            elif c == "]" and body[i - 1:i] == "{" and body[i + 1:i + 2] == "}":
                c = "["
        out.append(c)
        i += 1
    return head + sep + "".join(out)


def is_hebrew(tex: str) -> bool:
    return HEBREW_RE.search(tex) is not None


LIST_START_RE = re.compile(r"(\\begin\{enumerate\})\[([^\]\n]*?)\bstart\s*=\s*(\d+)\s*,?\s*([^\]\n]*)\]")


def list_starts(tex: str) -> str:
    """\\begin{enumerate}[start=14], a numbered list that goes on after a figure or a remark, keeps its
    numbers: pandoc drops the option but reads \\setcounter{enumi}{13}, so say it that way."""
    def repl(m: re.Match) -> str:
        rest = (m.group(2) + m.group(4)).strip().strip(",").strip()
        return f"{m.group(1)}\\setcounter{{enumi}}{{{int(m.group(3)) - 1}}}" + (f"[{rest}]" if rest else "")
    return LIST_START_RE.sub(repl, tex)


OWN_HREF_RE = re.compile(r"^\\(?:provide|renew|new)command\*?\{\\href\}.*$", re.M)


def own_links(tex: str) -> str:
    """A Hebrew document cannot load hyperref (pdflatex stops on a link inside right-to-left text), so it
    defines \\href itself in its preamble. Drop that definition here: pandoc already reads \\href as a link."""
    head, sep, body = tex.partition("\\begin{document}")
    return OWN_HREF_RE.sub("", head) + sep + body if sep else tex


def preprocess(tex: str) -> str:

    tex = own_links(tex)
    tex = re.sub(r"\\global\s*\\long\s*\\def", r"\\def", tex)
    tex = re.sub(r"\\global\s*\\def", r"\\def", tex)
    tex = re.sub(r"\\long\s*\\def", r"\\def", tex)


    names = dict(DEFAULT_THEOREM_NAMES)
    for m in re.finditer(r"\\providecommand\{\\(\w+name)\}\{([^}]*)\}", tex):
        names[m.group(1)] = m.group(2)

    def repl(m: re.Match) -> str:
        key = m.group(1)
        return names.get(key, key[:-4].capitalize())

    tex = re.sub(r"\\protect\s*\\(\w+name)\b", repl, tex)
    tex = re.sub(r"\\text\{\\ensuremath\{([^{}]*)\}\}", r"\1", tex)
    tex = re.sub(r"\\protect\s*", "", tex)


    tex = re.sub(r"\\inputencoding\{[^}]*\}", "", tex)
    tex = re.sub(r"\\textbar(\{\})?", "|", tex)
    head, sep, body = tex.partition("\\begin{document}")
    if sep:
        tex = head + sep + re.sub(r"\\textquotedbl(?![A-Za-z])(?:\{\}|[ \t]*)", '"', body)
    tex = re.sub(r"\\(q?)quad\{\}", lambda m: "\u2003" * (2 if m.group(1) else 1), tex)
    tex = dewrapfig(tex)
    tex = unbox(tex)
    tex = margin_notes(tex)
    tex = list_starts(tex)
    tex = keep_layout(tex)
    tex = bidi(tex)
    if is_hebrew(tex):
        tex = unmirror(tex)
    return tex


def run_pandoc(args: list[str], stdin: str, log: list[str] | None = None) -> str:
    proc = subprocess.run(
        ["pandoc", *args],
        input=stdin,
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip())
    if log is not None:
        log.append(proc.stderr)
    return proc.stdout


SKIPPED_RE = re.compile(r"\[INFO\] Skipped '(.*?)' at line (\d+) column \d+", re.S)
LAYOUT_RE = re.compile(
    r"\\(?:begin|end)\{|\\(?:medskip|bigskip|smallskip|noindent|indent|newpage|clearpage|pagebreak|nopagebreak"
    r"|columnwidth|linewidth|textwidth|textheight|maketitle|tableofcontents|listoffigures|listoftables"
    r"|tiny|scriptsize|footnotesize|small|normalsize|large|Large|LARGE|huge|Huge|vspace|hspace|quad|qquad"
    r"|hfill|vfill|newgeometry|restoregeometry|centering|raggedright|raggedleft|par|null|relax|thispagestyle"
    r"|pagestyle|enskip|addvspace)(?![A-Za-z])"
)


def warn_dropped(log: list[str], tex: str, name: str) -> None:
    """Report text pandoc dropped from the document body. Spacing and layout commands are expected."""
    start = tex[:tex.find("\\begin{document}")].count("\n") + 1
    for m in SKIPPED_RE.finditer("\n".join(log)):
        if int(m.group(2)) > start and not LAYOUT_RE.match(m.group(1)):
            snippet = re.sub(r"\s+", " ", m.group(1))[:80]
            print(f"  ! {name}: line {m.group(2)}, {snippet} is not on the page (pandoc dropped it)", file=sys.stderr)


def inlines_to_text(inlines) -> str:
    out: list[str] = []
    for el in inlines:
        t = el.get("t")
        c = el.get("c")
        if t == "Str":
            out.append(c)
        elif t in ("Space", "SoftBreak"):
            out.append(" ")
        elif t == "LineBreak":
            out.append(" ")
        elif t == "Math":
            kind = c[0]["t"]
            out.append(("\\[%s\\]" if kind == "DisplayMath" else "\\(%s\\)") % c[1])
        elif t in ("Emph", "Strong", "SmallCaps", "Underline", "Strikeout", "Span"):
            out.append(inlines_to_text(c if t != "Span" else c[1]))
        elif t == "Link":
            out.append(inlines_to_text(c[1]))
        elif t == "Quoted":
            out.append("“" + inlines_to_text(c[1]) + "”")
        elif t == "Code":
            out.append(c[1])
        elif t == "RawInline":
            pass
    return "".join(out)


def meta_value_to_text(v) -> str:
    if v is None:
        return ""
    t = v.get("t")
    if t == "MetaInlines":
        return inlines_to_text(v["c"])
    if t == "MetaString":
        return v["c"]
    if t == "MetaList":
        return ", ".join(s for s in (meta_value_to_text(x) for x in v["c"]) if s)
    if t == "MetaBlocks":
        parts = []
        for b in v["c"]:
            if b.get("t") in ("Para", "Plain"):
                parts.append(inlines_to_text(b["c"]))
        return " ".join(parts)
    return ""


def extract_meta(tex: str) -> dict:
    doc = json.loads(run_pandoc(["-f", "latex", "-t", "json"], tex))
    meta = doc.get("meta", {})
    return {k: meta_value_to_text(v) for k, v in meta.items()}


THEOREM_STYLES = {
    "plain": ["thm", "theorem", "lem", "lemma", "prop", "proposition", "cor", "corollary",
              "claim", "fact", "conjecture", "criterion", "algorithm", "lemma*"],
    "definition": ["defn", "definition", "example", "exercise", "problem", "solution",
                   "notation", "axiom", "condition", "assumption", "question"],
    "remark": ["rem", "remark", "note", "case", "summary", "conclusion", "acknowledgement"],
}
STYLE_OF = {name: style for style, names in THEOREM_STYLES.items() for name in names}
DIV_RE = re.compile(r'<div( id="[^"]*")? class="([A-Za-z]+)(\*?)">')


STAR_RE = re.compile(r"\\newtheorem\*\{([^}]+)\}")


def strip_star_numbers(html: str, tex: str) -> str:
    for env in STAR_RE.findall(tex):
        pat = re.compile(r'(<div(?: id="[^"]*")? class="' + re.escape(env) + r'">\s*<p>)(<(?:strong|em)>)([^<]*?) \d+(</(?:strong|em)>)')
        html = pat.sub(r"\1\2\3\4", html)
    return html


def postprocess(html: str) -> str:

    def add_classes(m: re.Match) -> str:
        idattr, name, star = m.group(1) or "", m.group(2), m.group(3)
        style = STYLE_OF.get(name.lower())
        if style is None:
            return m.group(0)
        return f'<div{idattr} class="theorem theorem-{style} env-{name.lower()}">'

    html = DIV_RE.sub(add_classes, html)
    html = html.replace(f'<span style="color: {MARGIN_MARK}">', '<span class="marginnote">')
    html = re.sub(r'<div class="blankline">\s*</div>', '<div class="blank-line" aria-hidden="true"></div>', html)
    html = re.sub(r"<p>\s*</p>\n?", "", html)
    html = html.replace(" ◻", ' <span class="qed" aria-label="end of proof">∎</span>')
    html = html.replace("◻", '<span class="qed" aria-label="end of proof">∎</span>')
    return html


def to_html(tex: str, log: list[str] | None = None) -> str:
    return run_pandoc(
        [
            "-f", "latex",
            "-t", "html",
            "--mathjax",
            "--wrap=none",
            "--shift-heading-level-by=1",
            "--verbose",
        ],
        tex,
        log,
    )


DATE_FORMATS = ["%B %d, %Y", "%d %B %Y", "%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%B %Y"]


def parse_date(s: str) -> dt.date | None:
    s = s.strip()
    for fmt in DATE_FORMATS:
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def parse_sidecar(path: Path) -> dict:
    data: dict = {}
    if not path.exists():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, val = line.partition(":")
        key, val = key.strip(), val.strip()
        if val.startswith("[") and val.endswith("]"):
            data[key] = [v.strip().strip("'\"") for v in val[1:-1].split(",") if v.strip()]
        elif val.lower() in ("true", "false"):
            data[key] = val.lower() == "true"
        else:
            data[key] = val.strip("'\"")
    return data


TAG_RE = re.compile(r"<[^>]+>")
MATH_RE = re.compile(r'<span class="math (inline|display)">(.*?)</span>', re.S)


def first_paragraph_summary(html: str) -> str:
    m = re.search(r"<p>(.*?)</p>", html, re.S)
    if not m:
        return ""
    para = m.group(1)

    para = re.sub(r"^\s*<(strong|em)>[^<]*</\1>\.?\s*", "", para)

    segments: list[tuple[bool, str]] = []
    pos = 0
    for mm in MATH_RE.finditer(para):
        if mm.start() > pos:
            segments.append((False, para[pos:mm.start()]))
        segments.append((True, mm.group(2)))
        pos = mm.end()
    if pos < len(para):
        segments.append((False, para[pos:]))

    out = ""
    for is_math, text in segments:
        piece = unescape(text if is_math else TAG_RE.sub("", text))
        if is_math:
            piece = piece.replace("\\[", "\\(").replace("\\]", "\\)")
        if len(out) + len(piece) > SUMMARY_CHARS:
            if not is_math:
                cut = piece[: max(0, SUMMARY_CHARS - len(out))]
                cut = cut.rsplit(" ", 1)[0]
                out += cut
            out = out.rstrip(" ,;:") + "…"
            break
        out += piece
    return re.sub(r"\s+", " ", out).strip()


def yaml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


FILENAME_RE = re.compile(r"^(?:(\d{4}-\d{2}-\d{2})-)?(.+)$")


def split_stem(stem: str) -> tuple[str | None, str]:
    """The date and the slug in a file name. The -type- ending that states the kinds is left out of the slug,
    so it never reaches the address of the page or the names of its files."""
    m = FILENAME_RE.match(TYPE_RE.sub("", stem))
    date_str, slug = m.group(1), m.group(2)
    return date_str, re.sub(r"[^a-z0-9-]+", "-", slug.lower()).strip("-")


def page_kinds(tex_path: Path) -> tuple[list[str], str]:
    """The kinds of a page, read from the ending of its file name, and what is wrong with that ending
    (empty when nothing is). The order of the letters does not matter. A cover has no kind."""
    if tex_path.name == COVER:
        return [], ""
    m = TYPE_RE.search(tex_path.stem)
    if not m:
        return [], "its name has no -type- ending"
    letters = m.group(1).lower()
    unknown = [c for c in dict.fromkeys(letters) if c not in KIND_LETTERS]
    if unknown:
        return [], f"{', '.join(unknown)} in its -type- ending is not a kind"
    if len(set(letters)) != len(letters):
        return [], "its -type- ending repeats a letter"
    return [kind for letter, kind in KIND_LETTERS.items() if letter in letters], ""


def locate(tex_path: Path, types: dict[str, str] = TYPES) -> tuple[str, str, str, str] | None:
    for folder, section in types.items():
        base = LATEX_DIR / folder
        try:
            parts = tex_path.relative_to(base).parts[:-1]
        except ValueError:
            continue
        if not parts:
            return None
        return section, parts[0], "/".join(parts[1:]), split_stem(tex_path.stem)[1]
    return None


def url_part(s: str) -> str:
    """A path segment as Hugo writes it into the URL: lowercase, spaces to dashes, other punctuation dropped."""
    return re.sub(r"[^\w.~+#-]", "", re.sub(r"\s+", "-", s.strip().lower()))


def page_url(section: str, subject: str, topic: str, slug: str) -> str:
    parts = [section, subject, *topic.split("/"), slug]
    return "/" + "/".join(url_part(p) for p in parts if p) + "/"


@functools.lru_cache(maxsize=None)
def previous_locations(tex_path: Path) -> list[tuple[str, str, str, str]]:
    """Where a .tex lived before it was moved or renamed, from git history. Emails sent then link there."""
    then = {**TYPES, **{old: old for old in OLD_NAMES.values()}}
    rel = tex_path.relative_to(ROOT).as_posix()
    proc = subprocess.run(["git", "-c", "core.quotePath=false", "log", "--follow", "--name-status", "--format=", "--", rel],
                          cwd=ROOT, capture_output=True, text=True)
    if proc.returncode != 0:
        return []
    out: list[tuple[str, str, str, str]] = []
    for line in proc.stdout.splitlines():
        fields = line.split("\t")
        status = fields[0]
        if status.startswith(("A", "C")):
            break  # the file starts here; --follow would go on into the file it was copied from
        if status.startswith("R"):
            if int(status[1:] or 0) < 90:
                break
            loc = locate(ROOT / fields[1], then)
            if loc and loc not in out:
                out.append(loc)
    return out


def old_folder_addresses(base: Path) -> dict[Path, list[str]]:
    """The addresses folder pages had under a section name that is gone. A folder keeps such an address
    when a page inside it lived there under the old name, in the same subject and the same folders."""
    out: dict[Path, list[str]] = {}
    for tex in base.rglob("*.tex"):
        here = locate(tex)
        if not here:
            continue
        for old in previous_locations(tex):
            if old[0] in TYPES.values() or old[1:3] != here[1:3]:
                continue
            folder = tex.parent
            while folder != base:
                url = "/" + "/".join(url_part(p) for p in [old[0], *folder.relative_to(base).parts]) + "/"
                if url not in out.setdefault(folder, []):
                    out[folder].append(url)
                folder = folder.parent
    return out


CURRENT_URLS: set[str] = set()


def keep_old_addresses(tex_path: Path, here: tuple[str, str, str, str], files: list[str]) -> tuple[list[str], list[Path]]:
    """Redirect the page's old URLs to it and keep its files (PDF, page images, .tex) at their old paths too,
    so links in emails sent before a move still work. Returns the old page URLs for Hugo's aliases, and the
    old folders of its files so that the images it shows can be kept there as well. The address of a cover
    is the address of its folder."""
    cover = tex_path.name == COVER
    new_url = page_url(*here[:3], "" if cover else here[3])
    new_dir = FILES_DIR / here[0] / here[1] / here[2]
    aliases, old_dirs = [], []
    for section, subject, topic, slug in previous_locations(tex_path):
        url = page_url(section, subject, topic, "" if cover else slug)
        if url == new_url or url in CURRENT_URLS or url in aliases:
            continue
        aliases.append(url)
        old_dir = FILES_DIR / section / subject / topic
        if old_dir != new_dir and old_dir not in old_dirs:
            old_dirs.append(old_dir)
        for name in files:
            src = new_dir / name
            if src.is_file():
                dst = old_dir / (slug + name[len(here[3]):])
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
    return aliases, old_dirs


def keep_old_images(rel: str, images: list[str], old_dirs: list[Path]) -> None:
    """Keep the images a moved page shows at their old paths too."""
    for old_dir in old_dirs:
        for inner in images:
            src = FILES_DIR / rel / inner
            if src.is_file():
                dst = old_dir / inner
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)


COLOR_RE = re.compile(r'<(span|div) style="color: ([a-zA-Z]+)">')
KNOWN_COLORS = {"black", "blue", "violet", "teal", "magenta", "red", "green", "orange", "gray", "grey", "brown", "cyan", "purple", "olive", "lime", "pink"}
IMG_RE = re.compile(r'<img src="([^"]+)"([^>]*)/?>')
H2_RE = re.compile(r'<h2( id="[^"]*")?>(.*?)</h2>', re.S)
HEAD_RE = re.compile(r'<h([2-6]) id="([^"]*)">(.*?)</h\1>', re.S)


def colorize(html: str) -> str:
    def repl(m: re.Match) -> str:
        c = m.group(2).lower()
        return f'<{m.group(1)} class="tc tc-{c}">' if c in KNOWN_COLORS else m.group(0)
    return COLOR_RE.sub(repl, html)


IMG_EXTS = (".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif")
WRAP_SUFFIX_RE = re.compile(re.escape(WRAP_MARK) + r"(right|left)$")


def resolve_image(p: Path) -> Path:
    """LaTeX lets \\includegraphics omit the extension; pandoc does not. Fill it in."""
    if p.is_file() or p.suffix:
        return p
    for ext in IMG_EXTS:
        cand = p.with_name(p.name + ext)
        if cand.is_file():
            return cand
    return p


def copy_images(html: str, tex_dir: Path, rel: str, copied: list[str] | None = None) -> str:
    def repl(m: re.Match) -> str:
        src, attrs = m.group(1), m.group(2)
        wrap = ""
        w = WRAP_SUFFIX_RE.search(src)
        if w:
            wrap, src = w.group(1), src[:w.start()]
        if src.startswith(("http://", "https://", "/", "data:")):
            return m.group(0)
        p = resolve_image((tex_dir / src).resolve())
        try:
            inner = p.relative_to(tex_dir.resolve())
        except ValueError:
            return m.group(0)
        if not p.is_file():
            print(f"  ! missing image: {src} (in {tex_dir.name})", file=sys.stderr)
            return m.group(0)
        dst = FILES_DIR / rel / inner
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, dst)
        scrub_image(dst)
        if copied is not None:
            copied.append(inner.as_posix())
        attrs = re.sub(r'\s*alt="image"', ' alt=""', attrs)
        cls = f' class="fig-wrap fig-{wrap}"' if wrap else ""
        return f'<img src="/files/{rel}/{inner.as_posix()}"{cls}{attrs}>'
    return IMG_RE.sub(repl, html)


GIF_LINK_RE = re.compile(r'<a href="([^"]+)" class="uri">[^<]*</a>')
GIFS_PARA_RE = re.compile(r'<p>((?:\s|</?span[^>]*>|<img [^>]*class="anim"[^>]*>)+)</p>')


def inline_gifs(html: str, tex_dir: Path) -> str:
    """A bare link to a .gif shows as the animation itself when a file of the same name sits next to the
    .tex; the PDF keeps the link. GIFs alone in a paragraph sit side by side, the first link on the left."""
    def repl(m: re.Match) -> str:
        name = unquote(urlsplit(unescape(m.group(1))).path.rsplit("/", 1)[-1])
        if not name.lower().endswith(".gif"):
            return m.group(0)
        if not (tex_dir / name).is_file():
            print(f"  ! {name} is not next to the .tex (in {tex_dir.name}); the page shows the link", file=sys.stderr)
            return m.group(0)
        alt = escape(name[:-4].replace("_", " "))
        return f'<img src="{escape(name)}" alt="{alt}" lang="en" class="anim" loading="lazy">'
    def para(m: re.Match) -> str:
        imgs = re.findall(r"<img [^>]*>", m.group(1))
        return '<p class="gifs">' + "\n".join(imgs) + "</p>" if imgs else m.group(0)
    return GIFS_PARA_RE.sub(para, GIF_LINK_RE.sub(repl, html))


def copy_asset(src: str, tex_dir: Path, rel: str, copied: list[str] | None = None) -> str | None:
    """Copy a file referenced relative to the .tex into static/files and return its site URL."""
    if src.startswith(("http://", "https://", "/")):
        return src
    p = resolve_image((tex_dir / src).resolve())
    try:
        inner = p.relative_to(tex_dir.resolve())
    except ValueError:
        return None
    if not p.is_file():
        print(f"  ! missing file: {src} (in {tex_dir.name})", file=sys.stderr)
        return None
    dst = FILES_DIR / rel / inner
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(p, dst)
    scrub_image(dst)
    if copied is not None:
        copied.append(inner.as_posix())
    return f"/files/{rel}/{inner.as_posix()}"


PROOF_DIV = '<div class="proof">'


def add_figure(html: str, url: str, alt: str, caption: str, side: str) -> str:
    """Float a sidecar figure beside the proof (after the statement), or at the top if there is no proof."""
    from html import escape
    fig = f'<figure class="fig-wrap fig-{side}"><img src="{escape(url)}" alt="{escape(alt)}" loading="lazy">'
    if caption:
        fig += f"<figcaption>{escape(caption)}</figcaption>"
    fig += "</figure>\n"
    k = html.find(PROOF_DIV)
    return fig + html if k < 0 else html[:k] + fig + html[k:]


def strip_tags(s: str) -> str:
    return re.sub(r"\s+", " ", unescape(TAG_RE.sub("", s))).strip()


def shift_headings(html: str, by: int) -> str:
    def repl(m: re.Match) -> str:
        lvl = max(2, min(6, int(m.group(1)) - by))
        return f'<h{lvl} id="{m.group(2)}">{m.group(3)}</h{lvl}>'
    return HEAD_RE.sub(repl, html)


def normalize_levels(html: str) -> str:
    levels = sorted({int(l) for l in re.findall(r"<h([2-6]) id=", html)})
    if not levels:
        return html
    mapping = {l: i + 2 for i, l in enumerate(levels)}
    def repl(m: re.Match) -> str:
        lvl = mapping[int(m.group(1))]
        return f'<h{lvl} id="{m.group(2)}">{m.group(3)}</h{lvl}>'
    return HEAD_RE.sub(repl, html)


def toc_of(html: str, max_level: int = 3) -> list[dict]:
    out = []
    for m in HEAD_RE.finditer(html):
        lvl = int(m.group(1))
        if lvl <= max_level:
            out.append({"level": lvl, "id": m.group(2), "text": strip_tags(m.group(3))})
    return out


def split_parts(html: str) -> tuple[str, list[tuple[str, str]]]:
    heads = list(H2_RE.finditer(html))
    if not heads:
        return html, []
    intro = html[: heads[0].start()]
    parts = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(html)
        parts.append((strip_tags(m.group(2)), html[m.end():end]))
    return intro, parts


def split_trailing_box(chunk: str) -> tuple[str, str]:
    k = chunk.rfind('<div class="boxed">')
    if k < 0:
        return chunk, ""
    depth = 0
    for m in re.finditer(r"<div\b|</div>", chunk[k:]):
        depth += 1 if m.group(0) == "<div" else -1
        if depth == 0:
            end = k + m.end()
            if chunk[end:].strip():
                return chunk, ""
            return chunk[:k], chunk[k:end] + "\n"
    return chunk, ""


def with_notice(box: str, notice: str) -> str:
    if not box or not notice:
        return box
    k = box.rstrip().rfind("</div>")
    if k < 0:
        return box
    from html import escape
    return box[:k] + '<p class="notice">' + escape(notice) + "</p>" + box[k:]


def move_boxes(intro: str, parts: list[tuple[str, str]], notice: str = "") -> tuple[str, list[tuple[str, str]]]:
    if not parts:
        return intro, parts
    intro, box = split_trailing_box(intro)
    out = []
    for i, (title, chunk) in enumerate(parts):
        chunk = with_notice(box, notice) + chunk
        if i + 1 < len(parts):
            chunk, box = split_trailing_box(chunk)
        out.append((title, chunk))
    return intro, out


def should_split(side: dict, html: str) -> bool:
    if "split" in side:
        return side["split"] is True
    return len(html) > 80000 and len(H2_RE.findall(html)) >= 2



# ---- metadata scrubbing: nothing the site publishes may carry document, tool or camera metadata ----

PDF_INFO_KEYS = ("Title", "Subject", "Keywords", "Author", "Creator", "Producer", "CreationDate", "ModDate")


def pdf_metadata(path: Path) -> list[str]:
    """Names of metadata still present in a PDF (empty list = clean). Unverifiable counts as dirty."""
    if shutil.which("pdfinfo") is None:
        return ["pdfinfo not available to verify"]
    proc = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True, errors="replace")
    found = []
    for line in proc.stdout.splitlines():
        key, _, val = line.partition(":")
        if key.strip() in PDF_INFO_KEYS and val.strip():
            found.append(key.strip())
    raw = path.read_bytes()
    if b"/Metadata" in raw or b"xmpmeta" in raw:
        found.append("XMP")
    if PTEX_ENTRY_RE.search(raw):
        found.append("pdfTeX source entries")
    return found


PTEX_ENTRY_RE = re.compile(rb"/PTEX\.(?:FileName|Fullbanner)\s*\([^)]*\)|/PTEX\.PageNumber\s*\d+|/PTEX\.InfoDict\s*\d+\s+\d+\s+R")


def blank_pdf_metadata(path: Path) -> None:
    """Strip metadata in place without external tools: blank the Info dictionary, detach and blank XMP
    streams, and blank pdfTeX's source-file entries. Byte lengths are preserved so cross-references stay valid."""
    data = bytearray(path.read_bytes())

    def blank(a: int, b: int) -> None:
        data[a:b] = b" " * (b - a)

    def obj_start(num: bytes, gen: bytes) -> int:
        m = re.search(rb"(?<![0-9])" + num + rb"\s+" + gen + rb"\s+obj\b", data)
        return m.end() if m else -1

    for m in list(re.finditer(rb"/Info\s+(\d+)\s+(\d+)\s+R", data)):
        k = obj_start(m.group(1), m.group(2))
        if k < 0:
            continue
        a = data.find(b"<<", k)
        b = data.find(b">>", a)
        if 0 <= a < b:
            blank(a + 2, b)
    for m in list(re.finditer(rb"/Metadata\s+(\d+)\s+(\d+)\s+R", data)):
        k = obj_start(m.group(1), m.group(2))
        blank(m.start(), m.end())
        if k < 0:
            continue
        a = data.find(b"stream", k)
        b = data.find(b"endstream", a)
        if 0 <= a < b:
            blank(a + len(b"stream"), b)
    for m in list(PTEX_ENTRY_RE.finditer(data)):
        blank(m.start(), m.end())
    path.write_bytes(bytes(data))


def publish_pdf(src: Path, dst: Path) -> bool:
    """Copy a PDF into the site with its metadata stripped. qpdf rebuilds the file when available; the
    built-in stripper runs in every case. Only a file that is still dirty afterwards is left unpublished."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    done = False
    if shutil.which("qpdf"):
        proc = subprocess.run(["qpdf", "--empty", "--deterministic-id", "--pages", str(src), "--", str(dst)],
                              capture_output=True, text=True, errors="replace")
        done = proc.returncode in (0, 3) and dst.is_file()  # 3 = warnings only
    if not done:
        shutil.copyfile(src, dst)
    blank_pdf_metadata(dst)
    left = pdf_metadata(dst)
    if left:
        dst.unlink(missing_ok=True)
        print(f"  ! not publishing {src.name}: metadata survived stripping ({', '.join(left)})", file=sys.stderr)
        return False
    return True


COMMENT_LINE_RE = re.compile(r"^[ \t]*%.*\n?", re.M)
COMMENT_ENV_RE = re.compile(r"\\begin\{comment\}.*?\\end\{comment\}[ \t]*\n?", re.S)


def scrub_tex(tex: str) -> str:
    """The published .tex: no editor banner, no comment lines, no comment environments."""
    tex = COMMENT_ENV_RE.sub("", tex)
    tex = COMMENT_LINE_RE.sub("", tex)
    return re.sub(r"\n{3,}", "\n\n", tex).strip() + "\n"


JPEG_DROP = {0xE1, 0xEB, 0xED, 0xFE}  # APP1 (EXIF/XMP), APP11 (content credentials), APP13 (Photoshop/IPTC), COM
PNG_DROP = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME", b"caBX"}  # caBX: content credentials


def scrub_image(path: Path) -> bool:
    """Strip EXIF/XMP/IPTC/comment segments from a JPEG or text/EXIF/time chunks from a PNG, in place."""
    data = path.read_bytes()
    if data[:2] == b"\xff\xd8":
        out = bytearray(b"\xff\xd8")
        i = 2
        while i + 4 <= len(data) and data[i] == 0xFF:
            marker = data[i + 1]
            if marker == 0xDA:
                out += data[i:]
                break
            seglen = int.from_bytes(data[i + 2:i + 4], "big")
            if marker not in JPEG_DROP:
                out += data[i:i + 2 + seglen]
            i += 2 + seglen
        else:
            return False
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        out = bytearray(data[:8])
        i = 8
        while i + 8 <= len(data):
            length = int.from_bytes(data[i:i + 4], "big")
            ctype = data[i + 4:i + 8]
            chunk = data[i:i + 12 + length]
            if ctype not in PNG_DROP:
                out += chunk
            i += 12 + length
    else:
        return False
    if bytes(out) != data:
        path.write_bytes(bytes(out))
        return True
    return False


def scrub_images_under(root: Path) -> int:
    n = 0
    if root.is_dir():
        for p in root.rglob("*"):
            if p.suffix.lower() in (".jpg", ".jpeg", ".png") and scrub_image(p):
                n += 1
    return n


def proof_form(section: str, kinds: list[str]) -> bool:
    """Whether a page is published the way a proof is: compiled to PDF without being asked, with images of
    its pages, and emailed with both. Any other page is emailed as a link and gets a PDF only on request.
    This is the one place that decides it. It goes by the section, as it always has; the kinds of the page
    are passed in so that the rule can change here alone."""
    return section == "english"


def wants_pdf(proof: bool, side: dict, folder_side: dict) -> bool:
    """A page in the proof form is compiled unless its sidecar says `pdf: false`. Any other page is compiled
    only when its own sidecar, or the `_index.yaml` of its lecture folder, says `pdf: true`; the folder
    setting covers every lecture added later, and a lecture's own `pdf: false` still wins."""
    if side.get("pdf") is False:
        return False
    if proof:
        return True
    return side.get("pdf") is True or folder_side.get("pdf") is True


LATEX_ERR_RE = re.compile(r"^(?:!.*|.*:\d+: .*)$", re.M)
LIST_EXTS = (".toc", ".lof", ".lot", ".cot", ".fol", ".tol")  # contents, figures, tables; babel-hebrew spells them cot, fol, tol


def build_pdf(tex_path: Path, out_pdf: Path) -> bool:
    """Compile a .tex with pdflatex (cwd = its folder, aux files in a temp dir) into out_pdf. pdflatex runs
    again while the log asks for a rerun or the table of contents is still settling: the first pass has no
    contents page, the second adds one and shifts every page number it lists, the third is right."""
    if shutil.which("pdflatex") is None:
        print("  ! pdflatex not found; skipping PDF for " + tex_path.name, file=sys.stderr)
        return False
    with tempfile.TemporaryDirectory() as tmp:
        # Load pdfprivacy before the document's own preamble so every PDF comes out
        # without producer, dates, TeX banner, trailer ID or XMP, whatever the source says.
        cmd = ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "-file-line-error",
               f"-output-directory={tmp}", f"-jobname={tex_path.stem}",
               "\\RequirePackage[all]{pdfprivacy}\\input{" + tex_path.name + "}"]
        lists = b""
        for _ in range(4):
            proc = subprocess.run(cmd, cwd=tex_path.parent, capture_output=True, text=True, errors="replace")
            if proc.returncode != 0:
                errs = LATEX_ERR_RE.findall(proc.stdout)
                print(f"  ! pdflatex failed for {tex_path.name}: {errs[0] if errs else 'see log'}", file=sys.stderr)
                return False
            log = Path(tmp, tex_path.stem + ".log")
            rerun = log.exists() and "Rerun" in log.read_text(errors="replace")
            now = b"".join(p.read_bytes() for p in sorted(Path(tmp).iterdir()) if p.suffix in LIST_EXTS)
            if not rerun and now == lists:
                break
            lists = now
        pdf = Path(tmp, tex_path.stem + ".pdf")
        if not pdf.is_file():
            return False
        return publish_pdf(pdf, out_pdf)


PGM_HEAD_RE = re.compile(rb"P5\s+(\d+)\s+(\d+)\s+(\d+)\s")
INK = 250  # gray level below which a pixel counts as ink


def pgm_pages(pdf: Path, dpi: int) -> list[tuple[int, int, bytes]]:
    out = subprocess.run(["pdftoppm", "-r", str(dpi), "-gray", str(pdf)], capture_output=True, check=True).stdout
    pages, i = [], 0
    while i < len(out):
        m = PGM_HEAD_RE.match(out, i)
        if not m:
            break
        w, h = int(m.group(1)), int(m.group(2))
        start = m.end()
        pages.append((w, h, out[start:start + w * h]))
        i = start + w * h
    return pages


def ink_box(w: int, h: int, px: bytes, dpi: int) -> tuple[int, int, int, int] | None:
    """Bounding box of the page's ink, ignoring a lone page number at the bottom."""
    first = re.compile(rb"[\x00-\xf9]")
    last = re.compile(rb"[\x00-\xf9][\xfa-\xff]*$")
    rows = [k for k in range(h) if min(px[k * w:(k + 1) * w]) < INK]
    if not rows:
        return None
    blocks, start, prev = [], rows[0], rows[0]
    for r in rows[1:]:
        if r - prev > dpi // 15:
            blocks.append((start, prev))
            start = r
        prev = r
    blocks.append((start, prev))

    def hspan(r0: int, r1: int) -> tuple[int, int]:
        lo, hi = w, 0
        for k in range(r0, r1 + 1):
            row = px[k * w:(k + 1) * w]
            m = first.search(row)
            if m:
                lo, hi = min(lo, m.start()), max(hi, last.search(row).start() + 1)
        return lo, hi
    if len(blocks) > 1:
        b0, b1 = blocks[-1]
        lo, hi = hspan(b0, b1)
        if b1 - b0 < dpi * 0.3 and hi - lo < dpi * 0.6 and b0 > h * 0.8:
            blocks.pop()  # centred page number
    top, bot = blocks[0][0], blocks[-1][1]
    lo, hi = hspan(top, bot)
    return lo, top, hi, bot + 1


def render_previews(pdf: Path, out_dir: Path, slug: str, dpi: int = 150) -> list[Path]:
    """One cropped PNG per page, for the email."""
    if shutil.which("pdftoppm") is None:
        print("  ! pdftoppm not found; skipping previews for " + pdf.name, file=sys.stderr)
        return []
    out = []
    pad = dpi // 5
    for n, (w, h, px) in enumerate(pgm_pages(pdf, dpi), 1):
        box = ink_box(w, h, px, dpi)
        if box is None:
            continue
        x, y = max(0, box[0] - pad), max(0, box[1] - pad)
        W, H = min(w, box[2] + pad) - x, min(h, box[3] + pad) - y
        dst = out_dir / f"{slug}-{n}"
        subprocess.run(["pdftoppm", "-r", str(dpi), "-png", "-f", str(n), "-l", str(n), "-singlefile",
                        "-x", str(x), "-y", str(y), "-W", str(W), "-H", str(H), str(pdf), str(dst)],
                       check=True, capture_output=True)
        scrub_image(dst.with_suffix(".png"))
        out.append(dst.with_suffix(".png"))
    return out


def convert_one(tex_path: Path, section: str, subject: str, topic: str, verbose: bool, pdf: bool = False) -> Path:
    date_str, slug = split_stem(tex_path.stem)

    tex = preprocess(read_tex(tex_path))
    meta = extract_meta(tex)
    log: list[str] = []
    body = postprocess(strip_star_numbers(to_html(tex, log), tex))
    warn_dropped(log, tex, tex_path.name)
    body = rule_tables(label_proofs(label_abstract(body, abstract_name(tex)), proof_name(tex)), tex)
    side = parse_sidecar(tex_path.with_suffix(".yaml"))
    cover = tex_path.name == COVER
    lectures = [] if cover or not (tex_path.parent / COVER).is_file() else sorted(
        t for t in tex_path.parent.glob("*.tex") if t.name != COVER)
    folder_side = parse_sidecar(tex_path.parent / "_index.yaml") if lectures else {}

    title = side.get("title") or meta.get("title") or slug.replace("-", " ").title()
    author = side.get("author") or meta.get("author", "")
    kinds, problem = page_kinds(tex_path)
    if problem:
        print(f"  ! {tex_path.name} is built with no kind: {problem}; {KIND_HELP}", file=sys.stderr)

    date = None
    if "date" in side:
        date = parse_date(str(side["date"]))
    if date is None and date_str:
        date = parse_date(date_str)
    if date is None and meta.get("date") and not cover:
        date = parse_date(meta["date"])
    if date is None and not cover:
        date = dt.date.fromtimestamp(tex_path.stat().st_mtime)
        print(f"  ! no date for {tex_path.name}; using file mtime {date}", file=sys.stderr)

    summary = side.get("summary") or first_paragraph_summary(body)
    tags = side.get("tags", [])
    if isinstance(tags, str):
        tags = [tags]


    rel = f"{section}/{subject}" + (f"/{topic}" if topic else "")
    out_files = FILES_DIR / rel
    out_files.mkdir(parents=True, exist_ok=True)
    links = {}
    if not cover:
        (out_files / f"{slug}.tex").write_text(scrub_tex(read_tex(tex_path)), encoding="utf-8")
        links["tex"] = f"/files/{rel}/{slug}.tex"
    ready_pdf = tex_path.with_suffix(".pdf")
    if ready_pdf.exists() and publish_pdf(ready_pdf, out_files / f"{slug}.pdf"):
        links["pdf"] = f"/files/{rel}/{slug}.pdf"
    previews: list[str] = []
    proof = proof_form(section, kinds)
    if pdf and not cover and wants_pdf(proof, side, folder_side):
        dst = out_files / f"{slug}.pdf"
        if "pdf" in links or build_pdf(tex_path, dst):
            links["pdf"] = f"/files/{rel}/{slug}.pdf"
            if proof:  # page images go into the email of a proof; any other page is emailed as a link
                previews = [f"/files/{rel}/{p.name}" for p in render_previews(dst, out_files, slug)]

    files = [url.rsplit("/", 1)[1] for url in [*links.values(), *previews]]
    aliases, old_dirs = keep_old_addresses(tex_path, (section, subject, topic, slug), files)

    lang = side.get("lang") or ("he" if is_hebrew(tex) else "")
    fm = [
        "---",
        f"title: {yaml_str(title)}",
        *([f"date: {date.isoformat()}"] if date else []),
        f"subject: {yaml_str(subject)}",
        f"topic: {yaml_str(topic)}",
        f"summary: {yaml_str(summary)}",
        f"tags: [{', '.join(yaml_str(t) for t in tags)}]",
        f"kinds: {json.dumps(kinds)}",
    ]
    if author:
        fm.append(f"author: {yaml_str(author)}")
    for ext, url in links.items():
        fm.append(f"{ext}: {yaml_str(url)}")
    if previews:
        fm.append(f"previews: {json.dumps(previews)}")
    if lang:
        fm.append(f"lang: {yaml_str(lang)}")
    if side.get("draft") is True:
        fm.append("draft: true")
    if side.get("weight"):
        fm.append(f"weight: {side['weight']}")
    if aliases:
        fm.append(f"aliases: {json.dumps(aliases)}")
    fm.append("---")

    out_dir = CONTENT_DIR / rel
    out_dir.mkdir(parents=True, exist_ok=True)
    images: list[str] = []
    body = colorize(copy_images(inline_gifs(body, tex_path.parent), tex_path.parent, f"{rel}", images))
    if side.get("figure"):
        fig_url = copy_asset(str(side["figure"]), tex_path.parent, rel, images)
        if fig_url:
            fig_side = "left" if str(side.get("figure_side", "")).lower() == "left" else "right"
            body = add_figure(body, fig_url, str(side.get("figure_alt", "")), str(side.get("figure_caption", "")), fig_side)
            fm.insert(-1, f"figure: {yaml_str(fig_url)}")
    keep_old_images(rel, images, old_dirs)
    if cover:
        body = TOC_MARK_RE.sub("", body)
        out_path = out_dir / "_index.html"
        out_path.write_text("\n".join(fm[:-1] + ["layout: summary", "---"]) + "\n" + body, encoding="utf-8")
        if verbose:
            print(f"  {tex_path.relative_to(ROOT)}  ->  {out_path.relative_to(ROOT)}")
        return out_path
    if lectures:
        body = place_toc(normalize_levels(body), toc_name(tex), lang)
        extra = [] if side.get("weight") else [f"weight: {lectures.index(tex_path) + 1}"]
        fm[-1:-1] = extra + ["part: true", f"toc: {json.dumps(toc_of(body), ensure_ascii=False)}"]
    elif should_split(side, body):
        intro, parts = move_boxes(*split_parts(TOC_MARK_RE.sub("", body)), notice=str(side.get("notice") or ""))
        part_dir = out_dir / slug
        part_dir.mkdir(parents=True, exist_ok=True)
        head = fm[:-1] + ["layout: summary", "---"]
        out_path = part_dir / "_index.html"
        out_path.write_text("\n".join(head) + "\n" + intro, encoding="utf-8")
        for i, (ptitle, chunk) in enumerate(parts, 1):
            chunk = normalize_levels(chunk)
            pfm = [
                "---",
                f"title: {yaml_str(ptitle)}",
                f"date: {date.isoformat()}",
                f"subject: {yaml_str(subject)}",
                f"topic: {yaml_str(topic)}",
                f"weight: {i}",
                f"kinds: {json.dumps(kinds)}",
                "part: true",
                f"toc: {json.dumps(toc_of(chunk), ensure_ascii=False)}",
            ]
            if lang:
                pfm.append(f"lang: {yaml_str(lang)}")
            if side.get("draft") is True:
                pfm.append("draft: true")
            if aliases:  # each part is reachable under the old address of its summary too
                pfm.append(f"aliases: {json.dumps([f'{a}{i:02d}/' for a in aliases])}")
            pfm.append("---")
            (part_dir / f"{i:02d}.html").write_text("\n".join(pfm) + "\n" + chunk, encoding="utf-8")
        if verbose:
            print(f"  {tex_path.relative_to(ROOT)}  ->  {out_path.relative_to(ROOT)} (+{len(parts)})")
        return out_path
    out_path = out_dir / f"{slug}.html"
    body = place_toc(body, toc_name(tex), lang)
    out_path.write_text("\n".join(fm) + "\n" + body, encoding="utf-8")
    if verbose:
        print(f"  {tex_path.relative_to(ROOT)}  ->  {out_path.relative_to(ROOT)}")
    return out_path


SMALL_WORDS = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "nor", "of", "on", "or", "the", "to", "vs", "with"}


def folder_title(folder: str) -> str:
    """Title for a folder page. A name with capitals is kept as written; an all-lowercase one is
    title-cased, leaving short words like "of" and "and" lowercase after the first word.
    chapter-<n>-<name> becomes "Chapter <n>: <Name>"."""
    m = re.fullmatch(r"chapter-(\d+)-(.+)", folder, re.I)
    if m:
        return f"Chapter {m.group(1)}: {folder_title(m.group(2))}"
    words = folder.replace("-", " ").replace("_", " ").split()
    if any(c.isupper() for c in folder):
        return " ".join(words)
    return " ".join(w if i and w in SMALL_WORDS else w[:1].upper() + w[1:] for i, w in enumerate(words))


def write_section_indexes(base: Path, section: str) -> None:
    old_addresses = old_folder_addresses(base)
    dirs = {tex.parent for tex in base.rglob("*.tex")}
    all_dirs = set()
    for d in dirs:
        while d != base:
            all_dirs.add(d)
            d = d.parent
    for d in sorted(all_dirs):
        if (d / COVER).is_file():
            continue
        rel = d.relative_to(base)
        out = CONTENT_DIR / section / rel / "_index.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        folder = d.name
        title = folder_title(folder)
        side = parse_sidecar(d / "_index.yaml")
        # Old addresses that should lead to this folder page, e.g. of a collection cover that was removed.
        aliases = side.get("aliases") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        aliases = aliases + [url for url in old_addresses.get(d, []) if url not in aliases]
        out.write_text(
            "---\n"
            f"title: {yaml_str(title)}\n"
            "layout: bysubject\n"
            f"folder: {yaml_str(folder)}\n"
            f"subject: {yaml_str(rel.parts[0])}\n"
            # Its place among the folders of a course; folders without one follow, by name.
            + (f"weight: {side['weight']}\n" if side.get("weight") else "")
            + (f"aliases: {json.dumps(aliases)}\n" if aliases else "")
            + "---\n"
        )


def clean() -> None:
    for section in [*TYPES.values(), *OLD_NAMES.values()]:
        base = CONTENT_DIR / section
        if base.exists():
            for p in base.rglob("*.html"):
                p.unlink()
            for p in list(base.rglob("_index.md")) + list(base.rglob("_index.html")):
                if p.parent != base:
                    p.unlink()
            for d in sorted((d for d in base.rglob("*") if d.is_dir()), reverse=True):
                if not any(d.iterdir()):
                    d.rmdir()
            # What an earlier build left under a section name that is gone would be published again.
            if section not in TYPES.values() and not any(base.iterdir()):
                base.rmdir()
    if FILES_DIR.exists():
        shutil.rmtree(FILES_DIR)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clean", action="store_true")
    ap.add_argument("-q", "--quiet", action="store_true")
    ap.add_argument("--pdf", action="store_true", help="compile proofs, and summaries whose sidecar asks for it, to PDF; render page previews for proofs (needs pdflatex and pdftoppm)")
    args = ap.parse_args()

    if shutil.which("pandoc") is None:
        print("pandoc not found on PATH. Install it: https://pandoc.org/installing.html", file=sys.stderr)
        return 1


    clean()
    scrubbed = scrub_images_under(ROOT / "static" / "images") + scrub_images_under(LATEX_DIR)
    if scrubbed and not args.quiet:
        print(f"  stripped metadata from {scrubbed} image(s) in static/images and latex")

    for folder in TYPES:
        for tex_path in (LATEX_DIR / folder).rglob("*.tex"):
            loc = locate(tex_path)
            if loc:
                CURRENT_URLS.add(page_url(*loc))

    n_ok = n_err = 0
    for new, old in OLD_NAMES.items():  # a page exported into a folder that was renamed would drop off the site unseen
        for tex_path in sorted((LATEX_DIR / old).rglob("*.tex")) if (LATEX_DIR / old).is_dir() else []:
            n_err += 1
            print(f"  ✗ {tex_path.relative_to(ROOT)}: latex/{old}/ is now latex/{new}/, the page is not built; move it there",
                  file=sys.stderr)
    for folder, section in TYPES.items():
        base = LATEX_DIR / folder
        if not base.exists():
            continue
        write_section_indexes(base, section)
        for tex_path in sorted(base.rglob("*.tex")):
            parts = tex_path.relative_to(base).parts[:-1]
            if len(parts) == 0:
                print(f"  ! skipping {tex_path.name}: put it inside a subject folder, e.g. latex/{folder}/calculus-1/", file=sys.stderr)
                continue
            subject = parts[0]
            topic = "/".join(parts[1:])
            try:
                convert_one(tex_path, section, subject, topic, verbose=not args.quiet, pdf=args.pdf)
                n_ok += 1
            except Exception as e:
                n_err += 1
                print(f"  ✗ {tex_path.relative_to(ROOT)}: {e}", file=sys.stderr)
    print(f"converted {n_ok} file(s), {n_err} error(s)")
    return 1 if n_err else 0


if __name__ == "__main__":
    sys.exit(main())
