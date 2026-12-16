#!/usr/bin/env python3
"""
build_spec.py — One-click Markdown-to-LaTeX & PDF generator for AIE2 ISA Spec.

Reads the Markdown chapters in the repository root:
  - aie2_isa.md
  - 01_*.md .. 99_*.md (sorted lexicographically)
Generates structured XeLaTeX files under tex/chapters/ and
master document tex/aie2_isa.tex, then compiles tex/aie2_isa.pdf
via tectonic (unless --tex-only is passed).

Special support:
  - Fenced ```text blocks starting with `Slot:`, `Bundle:`, or `Format:` that
    contain ASCII bit-boxes (+---+ / | field | / widths) are validated and
    rendered as authentic RISC-V / ARM vector TikZ bitfield diagrams!
  - GitHub-style alerts (> [!NOTE], > [!TIP], > [!IMPORTANT], > [!WARNING],
    > [!CAUTION]) render as colored architectural callout boxes.
  - Pipe tables render as page-breaking proportional `longtable`s with booktabs.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Optional, Tuple


SPEC_DIR = Path(__file__).resolve().parent.parent
TEX_DIR = Path(__file__).resolve().parent
CHAPTERS_DIR = TEX_DIR / "chapters"


LATEX_ESCAPES = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    "∈": r"\ensuremath{\in}",
    "←": r"\ensuremath{\leftarrow}",
    "→": r"\ensuremath{\rightarrow}",
    "↔": r"\ensuremath{\leftrightarrow}",
}


def escape_latex(text: str) -> str:
    """Escape plain text for LaTeX while allowing clean line breaks on underscores/dots."""
    out = []
    for ch in text:
        if ch == "_":
            out.append(r"\_\allowbreak{}")
        elif ch in LATEX_ESCAPES:
            out.append(LATEX_ESCAPES[ch])
        else:
            out.append(ch)
    return "".join(out)


def escape_code_inline(code: str) -> str:
    """Escape inline code for \\isacode{...} with safe line-break points."""
    out = []
    for ch in code:
        if ch == "_":
            out.append(r"\_\allowbreak{}")
        elif ch in (",", "/", "|"):
            out.append(ch + r"\allowbreak{}")
        elif ch == "{":
            out.append(r"\{\allowbreak{}")
        elif ch in LATEX_ESCAPES:
            out.append(LATEX_ESCAPES[ch])
        else:
            out.append(ch)
    return "".join(out)


def convert_inline(text: str) -> str:
    """Convert inline Markdown (**bold**, *italic*, `code`, $math$, [link](url)) to LaTeX."""
    tokens: List[str] = []

    def stash(latex_frag: str) -> str:
        idx = len(tokens)
        tokens.append(latex_frag)
        return f"\x00TOK{idx}\x00"

    def _convert(sub: str) -> str:
        # 1. Inline code `...`
        sub = re.sub(
            r"`([^`]+)`",
            lambda m: stash(rf"\isacode{{{escape_code_inline(m.group(1))}}}"),
            sub,
        )
        # 2. Inline math $...$
        sub = re.sub(
            r"(?<!\$)\$(?!\$)([^$\n]+?)(?<!\$)\$(?!\$)",
            lambda m: stash(f"${m.group(1)}$"),
            sub,
        )
        # 3. Markdown links [label](target)
        def repl_link(m: re.Match) -> str:
            label_raw, url = m.group(1), m.group(2).strip()
            label_tex = _convert(label_raw)
            if url.startswith(("http://", "https://")):
                url_esc = url.replace("%", r"\%").replace("#", r"\#")
                return stash(rf"\href{{{url_esc}}}{{{label_tex}}}")
            if re.fullmatch(r"[A-Za-z0-9_./-]+\.md", url):
                stem = Path(url).stem
                return stash(rf"\hyperref[ch:{stem}]{{{label_tex}}}")
            return stash(label_tex)

        sub = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", repl_link, sub)
        # 4. Bold **...** then Italic *...*
        sub = re.sub(
            r"\*\*([^*]+)\*\*",
            lambda m: stash(rf"\textbf{{{_convert(m.group(1))}}}"),
            sub,
        )
        sub = re.sub(
            r"(?<!\*)\*([^*\n]+)\*(?!\*)",
            lambda m: stash(rf"\textit{{{_convert(m.group(1))}}}"),
            sub,
        )
        return escape_latex(sub)

    escaped = _convert(text)
    for _ in range(8):
        if "\x00TOK" not in escaped:
            break
        escaped = re.sub(
            r"\x00TOK(\d+)\x00",
            lambda m: tokens[int(m.group(1))],
            escaped,
        )
    return escaped


def escape_svg_text(text: str, is_mono: bool) -> str:
    """Escape single-line SVG <text> content for a TikZ node without line-break glues."""
    svg_escapes = {
        "\\": r"\textbackslash{}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "{": r"\{",
        "}": r"\}",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
        "<": r"\textless{}",
        ">": r"\textgreater{}",
    }
    out: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\u3000":
            out.append(r"\hspace*{1em}")
            i += 1
            continue
        if is_mono and ch == " " and i + 1 < n and text[i + 1] == " ":
            run = 0
            while i < n and text[i] == " ":
                run += 1
                i += 1
            out.append(r"\ " * run)
            continue
        out.append(svg_escapes.get(ch, ch))
        i += 1
    return "".join(out)


def render_svg_to_tikz(svg_path: Path, target_width_mm: float = 166.0) -> Optional[str]:
    """Convert structured architectural SVG figures (rect/line/polygon/text) into native vector TikZ."""
    try:
        root = ET.parse(svg_path).getroot()
    except Exception:
        return None

    try:
        svg_w = float(root.attrib["width"])
        svg_h = float(root.attrib["height"])
    except (KeyError, ValueError):
        return None
    if svg_w <= 0 or svg_h <= 0:
        return None

    s = target_width_mm / svg_w  # mm per SVG px
    pt_per_px = s * 2.8452756    # TeX pt per SVG px

    out = [r"\begin{tikzpicture}[x=1mm,y=1mm]"]
    out.append(rf"  \path (0,0) rectangle ({svg_w * s:.3f},{-svg_h * s:.3f});")

    for elem in root:
        tag = elem.tag.split("}")[-1]
        attr = elem.attrib

        if tag == "rect":
            rx = float(attr.get("x", "0"))
            ry = float(attr.get("y", "0"))
            rw = float(attr.get("width", "0"))
            rh = float(attr.get("height", "0"))
            stroke = attr.get("stroke", "none").strip()
            fill = attr.get("fill", "none").strip()
            # Skip full-canvas unstroked background rectangle
            if stroke.lower() == "none" and rx == 0 and ry == 0 and abs(rw - svg_w) < 1e-3:
                continue
            styles = ["line width=0.45pt"]
            if fill.upper() == "#FFFFFF":
                styles.append("fill=white")
            if stroke.lower() != "none":
                styles.append("draw=IsaRule" if stroke.upper() == "#BBBBBB" else "draw=black")
            if "stroke-dasharray" in attr:
                styles.append("dash pattern=on 2.2pt off 1.6pt")
            st = ",".join(styles)
            out.append(
                rf"  \draw[{st}] ({rx * s:.3f},{-ry * s:.3f}) rectangle ({(rx + rw) * s:.3f},{-(ry + rh) * s:.3f});"
            )

        elif tag == "line":
            x1 = float(attr.get("x1", "0")) * s
            y1 = -float(attr.get("y1", "0")) * s
            x2 = float(attr.get("x2", "0")) * s
            y2 = -float(attr.get("y2", "0")) * s
            stroke = attr.get("stroke", "#000000").strip().upper()
            col = "IsaRule" if stroke == "#BBBBBB" else "black"
            out.append(rf"  \draw[line width=0.45pt,draw={col}] ({x1:.3f},{y1:.3f}) -- ({x2:.3f},{y2:.3f});")

        elif tag == "polygon":
            pts_raw = attr.get("points", "").strip().split()
            pts = []
            for p in pts_raw:
                if "," in p:
                    px_s, py_s = p.split(",", 1)
                    pts.append(f"({float(px_s) * s:.3f},{-float(py_s) * s:.3f})")
            if len(pts) >= 3:
                out.append(rf"  \fill[black] {' -- '.join(pts)} -- cycle;")

        elif tag == "text":
            txt = elem.text or ""
            if not txt:
                continue
            tx = float(attr.get("x", "0")) * s
            ty = -float(attr.get("y", "0")) * s
            anchor_svg = attr.get("text-anchor", "start").strip()
            anchor_tikz = {
                "start": "base west",
                "middle": "base",
                "end": "base east",
            }.get(anchor_svg, "base west")
            fill = attr.get("fill", "#000000").strip().upper()
            col_opt = ",text=IsaGray" if fill == "#444444" else ",text=black"
            ff = attr.get("font-family", "")
            is_mono = "Mono" in ff or "monospace" in ff
            fsize_px = float(attr.get("font-size", "12"))
            # Compensate slightly for DejaVu Sans Mono [Scale=0.86] / Sans [Scale=0.92]
            fsize_pt = fsize_px * pt_per_px * (1.08 if is_mono else 1.02)
            bskip_pt = fsize_pt * 1.2
            font_cmd = r"\ttfamily" if is_mono else r"\sffamily"
            escaped_txt = escape_svg_text(txt, is_mono=is_mono)
            out.append(
                rf"  \node[anchor={anchor_tikz},inner sep=0pt,outer sep=0pt{col_opt}] "
                rf"at ({tx:.3f},{ty:.3f}) {{{{\fontsize{{{fsize_pt:.2f}pt}}{{{bskip_pt:.2f}pt}}\selectfont{font_cmd} {escaped_txt}}}}};"
            )

    out.append(r"\end{tikzpicture}")
    return "\n".join(out)


def parse_bitfield_block(lines: List[str]) -> Optional[str]:
    """
    Detect and render structured ASCII bitfield diagrams into vector TikZ!

    Expected header on line 0:
      Slot: <name> (<N>-bit) ...
      Bundle: <name> (<N>-bit) ...
      Format: <name> (<N>-bit) ...
      Register: <name> (<N>-bit) ...
    Followed by one or more ASCII bit-box groups:
       19       15 14 ... 0     (optional bit index ruler)
      +-----------+---...-+
      |   field   |  ...  |
      +-----------+---...-+
           5b        ...        (widths like 5b, 1b, etc.)
    """
    non_empty = [ln.rstrip("\r") for ln in lines if ln.strip()]
    if len(non_empty) < 4:
        return None
    header = non_empty[0].strip()
    if not header.startswith(("Slot:", "Bundle:", "Format:", "Register:")):
        return None

    # Parse box rows: find each `| ... |` line and the width line below `+---+`
    rows: List[Tuple[int, List[Tuple[str, int]]]] = []
    i = 1
    while i < len(non_empty):
        ln = non_empty[i].strip()
        if ln.startswith("|") and ln.endswith("|"):
            # Check previous non-border line for starting MSB if present
            msb_override: Optional[int] = None
            if i >= 2 and non_empty[i - 1].strip().startswith("+"):
                ruler = non_empty[i - 2].strip()
                nums = re.findall(r"\d+", ruler)
                if nums:
                    msb_override = int(nums[0])
            cells = [c.strip() for c in ln.strip("|").split("|")]
            # Look for width line right after closing +---+
            widths: List[int] = []
            if i + 2 < len(non_empty) and non_empty[i + 1].strip().startswith("+"):
                wline = non_empty[i + 2].strip()
                wmatches = re.findall(r"(\d+)\s*b\b", wline)
                if len(wmatches) == len(cells):
                    widths = [int(w) for w in wmatches]
                    i += 3
                else:
                    return None
            else:
                return None

            row_total = sum(widths)
            msb = msb_override if msb_override is not None else (row_total - 1)
            rows.append((msb, list(zip(cells, widths))))
            continue
        i += 1

    if not rows:
        return None

    # RISC-V 手册风格：白底黑细框，只在字段边界标位号，无位宽行、无底色
    out = [r"\par\vspace{0.4em}\noindent\begin{minipage}{\textwidth}\centering"]
    total_width_mm = 160.0
    for row_idx, (msb_start, fields) in enumerate(rows):
        row_bits = sum(w for _, w in fields)
        if row_bits <= 0:
            continue
        unit = total_width_mm / float(row_bits)
        h = 6.0
        out.append(r"\begin{tikzpicture}[x=1mm,y=1mm,font=\footnotesize]")
        x = 0.0
        cur = msb_start
        for label, w in fields:
            wm = w * unit
            lsb = cur - w + 1
            out.append(rf"  \draw[line width=0.4pt] ({x:.2f},0) rectangle ({x+wm:.2f},{h});")
            for b2 in range(1, w):
                tx = x + b2 * unit
                out.append(rf"  \draw[line width=0.3pt] ({tx:.2f},0) -- ({tx:.2f},0.8);")
            if w == 1 or wm < 6.0:
                out.append(rf"  \node[anchor=south,inner sep=1pt] at ({x+wm/2:.2f},{h}) {{\scriptsize {cur}}};")
            else:
                out.append(rf"  \node[anchor=south west,inner sep=1pt] at ({x:.2f},{h}) {{\scriptsize {cur}}};")
                out.append(rf"  \node[anchor=south east,inner sep=1pt] at ({x+wm:.2f},{h}) {{\scriptsize {lsb}}};")
            lbl = label[2:] if label.startswith("0b") else label
            fs = r"\scriptsize" if wm < 3.2 * max(len(lbl), 1) else r"\footnotesize"
            max_lbl_mm = max(wm - 0.8, 0.7)
            out.append(
                rf"  \node[inner sep=0pt] at ({x+wm/2:.2f},{h/2:.2f}) "
                rf"{{\isabitlabel{{{max_lbl_mm:.2f}mm}}{{{fs}\ttfamily {escape_code_inline(lbl)}}}}};"
            )
            x += wm
            cur -= w
        out.append(r"\end{tikzpicture}\par\vspace{0.2em}")
    out.append(r"{\small\itshape " + escape_latex(header.replace("!", "")) + r"}\par")
    out.append(r"\end{minipage}\par\vspace{0.4em}")
    return "\n".join(out)


def render_table(table_lines: List[str]) -> str:
    """Convert a GFM pipe table into a proportional-width booktabs longtable."""
    rows: List[List[str]] = []
    for idx, ln in enumerate(table_lines):
        stripped = ln.strip()
        if stripped.startswith("|"):
            stripped = stripped[1:]
        if stripped.endswith("|"):
            stripped = stripped[:-1]
        # Split on unescaped pipes
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", stripped)]
        # Skip separator row |---|---|
        if idx == 1 and all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells):
            continue
        rows.append([c.replace(r"\|", "|") for c in cells])

    if not rows:
        return ""
    ncols = max(len(r) for r in rows)
    for r in rows:
        while len(r) < ncols:
            r.append("")

    # Estimate natural max visual width of each column to allocate proportions smartly
    col_weights = []
    for c in range(ncols):
        max_len = max(max(len(r[c]), 4) for r in rows)
        longest_tok = max(max((len(t) for t in re.split(r"[\s,，、/]+", r[c]) if t), default=4) for r in rows)
        weight = max(min(max_len ** 0.72, 26.0), longest_tok * 0.9, 3.5)
        col_weights.append(weight)
    total_w = sum(col_weights)
    # Usable width accounting for tabcolsep (2 * ncols * 6pt ~ ncols * 4.3mm)
    # Never exceed \textwidth (166 mm) minus (ncols-1) inner gaps of 10pt (~3.6 mm)
    usable_mm = max(min(172.0 - ncols * 4.5, 166.0 - (ncols - 1) * 3.6), 80.0)
    col_mms = [usable_mm * (w / total_w) for w in col_weights]

    col_spec = "@{}" + "".join(
        rf">{{\raggedright\sloppy\arraybackslash\footnotesize}}p{{{mm:.1f}mm}}" for mm in col_mms
    ) + "@{}"

    out = [
        r"\begingroup\setlength{\tabcolsep}{5pt}",
        rf"\begin{{longtable}}{{{col_spec}}}",
        r"\toprule",
    ]
    header_tex = " & ".join(
        rf"{{\sffamily {convert_inline(cell)}}}" for cell in rows[0]
    )
    out.append(header_tex + r" \\")
    out.append(r"\midrule")
    out.append(r"\endhead")

    for r_idx, row in enumerate(rows[1:]):
        row_tex = " & ".join(convert_inline(cell) for cell in row)
        out.append(row_tex + r" \\")

    out.append(r"\bottomrule")
    out.append(r"\end{longtable}")
    out.append(r"\endgroup")
    return "\n".join(out)


ALERT_MAP = {"NOTE": "说明", "TIP": "提示", "IMPORTANT": "注意", "WARNING": "注意", "CAUTION": "注意"}


def convert_markdown_chapter(md_path: Path) -> str:
    """Convert one Markdown file into a LaTeX chapter body."""
    raw = md_path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    out: List[str] = [f"% Auto-generated from {md_path.name} by build_spec.py — DO NOT EDIT BY HAND"]

    i = 0
    n = len(lines)
    chapter_emitted = False

    while i < n:
        ln = lines[i]
        stripped = ln.strip()

        # Blank line
        if not stripped:
            out.append("")
            i += 1
            continue

        # Horizontal rule
        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", stripped):
            out.append(r"\par\medskip")
            i += 1
            continue

        # Fenced code block ``` or ````
        m_fence = re.match(r"^(`{3,}|~{3,})(.*)$", stripped)
        if m_fence:
            fence_marker = m_fence.group(1)
            lang = m_fence.group(2).strip().lower()
            code_lines: List[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith(fence_marker):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1  # consume closing fence

            # Try bitfield parser first!
            bf_tex = parse_bitfield_block(code_lines)
            if bf_tex is not None:
                out.append(bf_tex)
            else:
                out.append(r"\begin{isacodeblock}")
                out.extend(code_lines)
                out.append(r"\end{isacodeblock}")
            continue

        # Display math $$ ... $$
        if stripped.startswith("$$"):
            if stripped.endswith("$$") and len(stripped) > 4:
                out.append(r"\[" + stripped[2:-2] + r"\]")
                i += 1
                continue
            math_lines: List[str] = []
            if len(stripped) > 2:
                math_lines.append(stripped[2:])
            i += 1
            while i < n and not lines[i].strip().endswith("$$"):
                math_lines.append(lines[i])
                i += 1
            if i < n:
                tail = lines[i].strip()[:-2]
                if tail:
                    math_lines.append(tail)
                i += 1
            out.append(r"\[")
            out.extend(math_lines)
            out.append(r"\]")
            continue

        # Headings # .. ####
        m_head = re.match(r"^(#{1,5})\s+(.*)$", stripped)
        if m_head:
            level = len(m_head.group(1))
            title_raw = m_head.group(2).strip()
            # Strip leading chapter/section number prefix so LaTeX numbering doesn't double
            clean_sec = re.sub(r"^\d+(?:\.\d+)+\s+", "", title_raw)
            title_tex = convert_inline(clean_sec)
            if level == 1 and not chapter_emitted:
                clean_ch = re.sub(r"^(第\s*[0-9一二三四五六七八九十]+\s*[章卷]\s*[：:·—\-]?\s*)", "", title_raw)
                out.append(rf"\chapter{{{convert_inline(clean_ch)}}}\label{{ch:{md_path.stem}}}")
                chapter_emitted = True
            elif level <= 2:
                out.append(rf"\section{{{title_tex}}}")
            elif level == 3:
                out.append(rf"\subsection{{{title_tex}}}")
            elif level == 4:
                out.append(rf"\subsubsection{{{title_tex}}}")
            else:
                out.append(rf"\paragraph{{{title_tex}}}")
            i += 1
            continue

        # Standalone Image ![caption](path)
        m_img = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$", stripped)
        if m_img:
            cap_raw, img_rel = m_img.group(1).strip(), m_img.group(2).strip()
            img_abs = (md_path.parent / img_rel).resolve()
            svg_abs = img_abs.with_suffix(".svg")
            tikz_fig = render_svg_to_tikz(svg_abs) if svg_abs.is_file() else None
            out.append(r"\begin{figure}[htbp]")
            out.append(r"  \centering")
            if tikz_fig is not None:
                out.append(tikz_fig)
            else:
                try:
                    tex_rel = os.path.relpath(img_abs, TEX_DIR).replace("\\", "/")
                except ValueError:
                    tex_rel = str(img_abs)
                out.append(rf"  \includegraphics[width=\textwidth,height=0.68\textheight,keepaspectratio]{{{tex_rel}}}")
            if cap_raw:
                out.append(rf"  \caption{{{convert_inline(cap_raw)}}}")
            out.append(r"\end{figure}")
            i += 1
            continue

        # Blockquote / GitHub Alert > ...
        if stripped.startswith(">"):
            q_lines: List[str] = []
            while i < n and lines[i].strip().startswith(">"):
                q_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            first_q = q_lines[0].strip() if q_lines else ""
            m_alert = re.match(r"^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$", first_q)
            if m_alert:
                kind = m_alert.group(1)
                rest_first = m_alert.group(2).strip()
                badge = ALERT_MAP[kind]
                body_lines = ([rest_first] if rest_first else []) + q_lines[1:]
                body_tex = "\n".join(
                    convert_inline(bl) if bl.strip() else r"\par" for bl in body_lines
                )
                out.append(rf"\begin{{isanote}}{{{badge}}}")
                out.append(body_tex)
                out.append(r"\end{isanote}")
            else:
                body_tex = "\n".join(
                    convert_inline(bl) if bl.strip() else r"\par" for bl in q_lines
                )
                out.append(r"\begin{isanote}{}")
                out.append(body_tex)
                out.append(r"\end{isanote}")
            continue

        # Pipe Table
        if "|" in stripped and (
            stripped.startswith("|")
            or (i + 1 < n and re.match(r"^\s*\|?\s*:?-{2,}:?\s*\|", lines[i + 1]))
        ):
            if i + 1 < n and re.search(r":?-{2,}:?", lines[i + 1]) and "|" in lines[i + 1]:
                t_lines: List[str] = []
                while i < n and "|" in lines[i] and lines[i].strip():
                    t_lines.append(lines[i])
                    i += 1
                out.append(render_table(t_lines))
                continue

        # Lists (unordered or ordered, supporting 2 levels of indentation)
        m_ul = re.match(r"^(\s*)([-*+])\s+(.*)$", ln)
        m_ol = re.match(r"^(\s*)(\d+)\.\s+(.*)$", ln)
        if m_ul or m_ol:
            list_stack: List[Tuple[int, str]] = []  # (indent, env)
            while i < n:
                cur = lines[i]
                if not cur.strip():
                    # Peek ahead: if next non-empty line is indented continuation or list item, keep going
                    if i + 1 < n and re.match(r"^(\s*)([-*+]|\d+\.)\s+", lines[i + 1]):
                        i += 1
                        continue
                    # An indented plain-text line after a blank line is a continuation paragraph
                    # of the enclosing item (CommonMark). Close nested lists whose markers sit at
                    # or right of the paragraph indent, then keep the paragraph inside the item,
                    # so that the numbering of the enclosing enumerate is not restarted.
                    nxt_line = lines[i + 1] if i + 1 < n else ""
                    nxt_indent = len(nxt_line) - len(nxt_line.lstrip())
                    if (
                        list_stack
                        and nxt_line.strip()
                        and nxt_indent >= 2
                        and nxt_indent > list_stack[0][0]
                        and not nxt_line.lstrip().startswith(("|", "```", "~~~", ">", "$$", "![", "#"))
                    ):
                        while len(list_stack) > 1 and nxt_indent <= list_stack[-1][0]:
                            _, closed_env = list_stack.pop()
                            out.append(rf"\end{{{closed_env}}}")
                        out.append("")
                        i += 1
                        continue
                    break
                mu = re.match(r"^(\s*)([-*+])\s+(.*)$", cur)
                mo = re.match(r"^(\s*)(\d+)\.\s+(.*)$", cur)
                if mu or mo:
                    indent = len((mu or mo).group(1))
                    env = "itemize" if mu else "enumerate"
                    item_txt = (mu or mo).group(3).strip()

                    while list_stack and indent < list_stack[-1][0]:
                        _, closed_env = list_stack.pop()
                        out.append(rf"\end{{{closed_env}}}")
                    opened = False
                    if not list_stack or indent > list_stack[-1][0]:
                        list_stack.append((indent, env))
                        out.append(rf"\begin{{{env}}}")
                        opened = True
                    elif list_stack[-1][1] != env:
                        _, closed_env = list_stack.pop()
                        out.append(rf"\end{{{closed_env}}}")
                        list_stack.append((indent, env))
                        out.append(rf"\begin{{{env}}}")
                        opened = True
                    if opened and mo and int(mo.group(2)) > 1:
                        # A list split by other content resumes at its Markdown number.
                        depth = sum(1 for _, e in list_stack if e == "enumerate")
                        counter = ("enumi", "enumii", "enumiii", "enumiv")[min(depth, 4) - 1]
                        out.append(rf"\setcounter{{{counter}}}{{{int(mo.group(2)) - 1}}}")

                    out.append(rf"  \item {convert_inline(item_txt)}")
                    i += 1
                elif list_stack and cur.startswith("  "):
                    # Wrapped continuation line inside current list item
                    out.append("  " + convert_inline(cur.strip()))
                    i += 1
                else:
                    break

            while list_stack:
                _, closed_env = list_stack.pop()
                out.append(rf"\end{{{closed_env}}}")
            continue

        # Normal paragraph
        para_lines: List[str] = [stripped]
        i += 1
        while i < n:
            nxt = lines[i].strip()
            if (
                not nxt
                or nxt.startswith(("#", ">", "```", "~~~", "$$", "!["))
                or re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", nxt)
                or re.match(r"^(\s*)([-*+]|\d+\.)\s+", lines[i])
                or (
                    "|" in nxt
                    and i + 1 < n
                    and "|" in lines[i + 1]
                    and re.search(r":?-{2,}:?", lines[i + 1])
                )
            ):
                break
            para_lines.append(nxt)
            i += 1
        out.append(convert_inline(" ".join(para_lines)))

    return "\n".join(out) + "\n"


def discover_markdown_chapters() -> List[Path]:
    """Find ordered non-empty Markdown spec chapters in the repository root."""
    chapters: List[Path] = []
    overview = SPEC_DIR / "aie2_isa.md"
    if overview.exists() and overview.stat().st_size > 0:
        chapters.append(overview)
    numbered = sorted(
        p
        for p in SPEC_DIR.glob("[0-9][0-9]_*.md")
        if p.is_file() and p.stat().st_size > 0
    )
    chapters.extend(numbered)
    return chapters


def find_tectonic() -> Optional[str]:
    for cand in [
        shutil.which("tectonic"),
        str(Path.home() / ".local/bin/tectonic"),
    ]:
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Build AIE2 ISA Spec LaTeX & PDF from Markdown.")
    parser.add_argument("--tex-only", action="store_true", help="Generate .tex files without running tectonic.")
    args = parser.parse_args()

    CHAPTERS_DIR.mkdir(parents=True, exist_ok=True)
    md_files = discover_markdown_chapters()
    if not md_files:
        print("WARN: No non-empty Markdown spec files found yet in", SPEC_DIR, file=sys.stderr)
        return 1

    includes: List[str] = []
    for idx, md_path in enumerate(md_files):
        tex_name = f"ch{idx:02d}_{md_path.stem}.tex"
        tex_path = CHAPTERS_DIR / tex_name
        tex_body = convert_markdown_chapter(md_path)
        tex_path.write_text(tex_body, encoding="utf-8")
        includes.append(rf"\input{{chapters/{tex_name}}}")
        print(f"[MD -> TEX] {md_path.name} -> tex/chapters/{tex_name}")

    master_tex = "\n".join(
        [
            r"% Auto-generated master file — run `python3 tex/build_spec.py` or `bash tex/build.sh` to update",
            r"\documentclass[10pt,a4paper,oneside,openany]{book}",
            r"\usepackage{aie2_isa_manual}",
            r"\begin{document}",
            r"\frontmatter",
            r"\makeisacover",
            r"\tableofcontents",
            r"\mainmatter",
            *includes,
            r"\end{document}",
            "",
        ]
    )
    master_path = TEX_DIR / "aie2_isa.tex"
    master_path.write_text(master_tex, encoding="utf-8")
    print(f"[MASTER]    Wrote {master_path.relative_to(SPEC_DIR)}")

    if args.tex_only:
        return 0

    tectonic = find_tectonic()
    if not tectonic:
        print("ERROR: `tectonic` binary not found in PATH or ~/.local/bin/tectonic", file=sys.stderr)
        return 1

    print(f"[PDF]       Compiling via {tectonic} ...")
    proc = subprocess.run(
        [tectonic, "-X", "compile", "aie2_isa.tex"],
        cwd=str(TEX_DIR),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        # Fallback to classic CLI invocation `tectonic aie2_isa.tex`
        proc = subprocess.run(
            [tectonic, "aie2_isa.tex"],
            cwd=str(TEX_DIR),
            capture_output=True,
            text=True,
        )
    if proc.returncode != 0:
        print(proc.stdout)
        print(proc.stderr, file=sys.stderr)
        return proc.returncode

    pdf_path = TEX_DIR / "aie2_isa.pdf"
    size_kb = pdf_path.stat().st_size / 1024.0 if pdf_path.exists() else 0.0
    combined_log = (proc.stdout or "") + "\n" + (proc.stderr or "")
    overfull = len(re.findall(r"Overfull \\hbox", combined_log))
    missing_ch = len(re.findall(r"Missing character:", combined_log))
    print(
        f"[OK]        Generated {pdf_path} ({size_kb:.1f} KiB) "
        f"[overfull_hbox={overfull}, missing_glyphs={missing_ch}]"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
