#!/usr/bin/env python3
"""Generate LaTeX/PGFPlots vector PDFs and 220-DPI PNGs for v0.7.0 results."""

from __future__ import annotations

import csv
import math
from pathlib import Path
import subprocess

APPS = {
    "moon": "Lunar LoG 5x5 (8,192 slots)",
    "energy": "Appliances Energy 2-stage (16,384 slots)",
}
BACKENDS = ("openfhe", "seal", "lattigo")
BACKEND_LABELS = {
    "openfhe": "OpenFHE 1.6.1",
    "seal": "SEAL 4.7.3",
    "lattigo": "Lattigo v6.3.0",
}
ROWS = [
    ("wide", "hoisted", "Wide, hoisted"),
    ("wide", "fast", "Wide, fast"),
    ("tight", "hoisted", "Tight, hoisted"),
    ("tight", "fast", "Tight, fast"),
]

PREAMBLE = r"""\documentclass[border=5mm]{standalone}
\usepackage[T1]{fontenc}
\usepackage{lmodern}
\usepackage{pgfplots}
\usepgfplotslibrary{groupplots}
\pgfplotsset{compat=1.18}
\definecolor{openfhe}{HTML}{8796A6}
\definecolor{seal}{HTML}{00877F}
\definecolor{lattigo}{HTML}{C97A2B}
\definecolor{pycol}{HTML}{8796A6}
\definecolor{natcol}{HTML}{00877F}
\definecolor{ink}{HTML}{253747}
\definecolor{muted}{HTML}{526579}
\definecolor{grid}{HTML}{DFE5EA}
\begin{document}
\begin{minipage}{18cm}
\sffamily\color{ink}
"""


def compile_tex(name: str, tex: str) -> None:
    Path(f"{name}.tex").write_text(tex + "\n", encoding="utf-8")
    subprocess.run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", f"{name}.tex"], check=True)
    subprocess.run(["pdftoppm", "-r", "220", "-png", "-singlefile", f"{name}.pdf", name], check=True)


def render_planner() -> None:
    selected = []
    with Path("planner_summary.csv").open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row["mode"] in ("joint", "cost", "optimize"):
                selected.append(row)
    selected.sort(key=lambda r: float(r["python_median_ms"]), reverse=True)
    top = selected[:10]
    if not top:
        raise ValueError("no joint/cost/optimize rows found in planner_summary.csv")

    labels = ",".join(
        f"{r['workload'].replace('_', ' ')} ({r['mode']})" for r in top
    )
    ymax = len(top) - 0.5
    highest = max(float(r["python_median_ms"]) for r in top)
    xmax = highest * 1.28 if highest else 1.0

    py_coords = []
    nat_coords = []
    notes = []
    for idx, row in enumerate(top):
        py_val = float(row["python_median_ms"])
        nat_val = float(row["native_median_ms"])
        spd = float(row["speedup_median"])
        py_coords.append(f"({py_val:.6g},{idx - 0.17:.2f})")
        nat_coords.append(f"({nat_val:.6g},{idx + 0.17:.2f})")
        notes.append(
            f"\\node[anchor=west,font=\\scriptsize,text=ink] "
            f"at (axis cs:{py_val:.6g},{idx - 0.17:.2f}) {{{py_val:.1f} ms}};"
        )
        notes.append(
            f"\\node[anchor=west,font=\\scriptsize,text=ink] "
            f"at (axis cs:{nat_val:.6g},{idx + 0.17:.2f}) {{{nat_val:.1f} ms ({spd:.1f}x)}};"
        )

    lines = [
        PREAMBLE,
        r"{\Large\bfseries Native C++17 planner speedup}\par\smallskip",
        r"{\small\color{muted} Median wall time across eight alternating blocks on top joint, cost, and optimize workloads.\par}",
        r"\medskip\small",
        r"\textcolor{pycol}{\rule{3mm}{2mm}}\, Pure Python\qquad"
        r"\textcolor{natcol}{\rule{3mm}{2mm}}\, Native C++17 (\texttt{rotkey::planner})\par\medskip",
        r"\begin{center}",
        r"\begin{tikzpicture}",
        r"\begin{axis}[",
        r"width=10.5cm,height=8.2cm,scale only axis,",
        f"xmin=0,xmax={xmax:g},ymin=-0.5,ymax={ymax:.1f},y dir=reverse,",
        f"ytick={{0,...,{len(top) - 1}}},yticklabels={{{labels}}},",
        r"axis x line*=bottom,axis y line*=left,axis line style={draw=muted!70},",
        r"xmajorgrids,ymajorgrids=false,grid style={draw=grid},tick align=outside,ytick style={draw=none},",
        r"xticklabel style={font=\small},yticklabel style={font=\scriptsize},",
        r"xlabel style={font=\small},scaled x ticks=false,clip=false,",
        r"xlabel={Planning time (ms)}]",
        r"\addplot[xbar,bar width=6pt,bar shift=0pt,draw=none,fill=pycol] coordinates {"
        + " ".join(py_coords) + "};",
        r"\addplot[xbar,bar width=6pt,bar shift=0pt,draw=none,fill=natcol] coordinates {"
        + " ".join(nat_coords) + "};",
        *notes,
        r"\end{axis}",
        r"\end{tikzpicture}",
        r"\end{center}",
        r"{\footnotesize\color{muted} Every native run matched pure Python byte-for-byte on the serialized plan and PlanningWork counters.\par}",
        r"\end{minipage}",
        r"\end{document}",
    ]
    compile_tex("planner", "\n".join(lines))


def read_backend_summary() -> dict[tuple[str, str, str, str], tuple[float, float]]:
    table = {}
    with Path("summary.csv").open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            key = (row["app"], row["budget"], row["mode"], row["backend"])
            vals = (float(row["total_ms"]), float(row["peak_mib"]))
            if any(not math.isfinite(v) or v < 0 for v in vals):
                raise ValueError(f"invalid value in summary.csv for {key}")
            table[key] = vals
    return table


def render_backends(table, name: str, metric_idx: int, divisor: float, title: str, desc: str, xlabel: str, foot: str) -> None:
    labels = ",".join(f"{{{lbl}}}" for _, _, lbl in ROWS)
    offsets = {"openfhe": -0.24, "seal": 0.0, "lattigo": 0.24}

    lines = [
        PREAMBLE,
        r"{\Large\bfseries " + title + r"}\par\smallskip",
        r"{\small\color{muted} " + desc + r"\par}",
        r"\medskip\small",
        r"\textcolor{openfhe}{\rule{3mm}{2mm}}\, OpenFHE 1.6.1\qquad"
        r"\textcolor{seal}{\rule{3mm}{2mm}}\, Microsoft SEAL 4.7.3\qquad"
        r"\textcolor{lattigo}{\rule{3mm}{2mm}}\, Lattigo v6.3.0\par\medskip",
        r"\begin{center}",
        r"\begin{tikzpicture}",
        r"\begin{groupplot}[",
        r"group style={group size=2 by 1,horizontal sep=10mm,yticklabels at=edge left},",
        r"width=6.6cm,height=6.8cm,scale only axis,",
        r"xmin=0,ymin=-0.5,ymax=3.5,y dir=reverse,ytick={0,1,2,3},",
        f"yticklabels={{{labels}}},",
        r"axis x line*=bottom,axis y line*=left,axis line style={draw=muted!70},",
        r"xmajorgrids,ymajorgrids=false,grid style={draw=grid},tick align=outside,ytick style={draw=none},",
        r"xticklabel style={font=\small,/pgf/number format/fixed,/pgf/number format/precision=2},",
        r"yticklabel style={font=\small},title style={font=\bfseries},",
        r"xlabel style={font=\small},scaled x ticks=false,clip=false,",
        r"xlabel={" + xlabel + r"}]",
    ]
    for app, heading in APPS.items():
        vals = {
            (budget, mode, backend): table[(app, budget, mode, backend)][metric_idx] / divisor
            for budget, mode, _ in ROWS
            for backend in BACKENDS
        }
        highest = max(vals.values(), default=0.0)
        xmax = highest * 1.30 if highest else 1.0
        lines.append(f"\\nextgroupplot[title={{{heading}}},xmax={xmax:g}]")
        notes = []
        for backend in BACKENDS:
            coords = []
            for row_idx, (budget, mode, _) in enumerate(ROWS):
                y = row_idx + offsets[backend]
                v = vals[(budget, mode, backend)]
                coords.append(f"({v:.12g},{y:.2f})")
                txt = f"{v:,.2f}".rstrip("0").rstrip(".")
                notes.append(
                    f"\\node[anchor=west,font=\\scriptsize,text=ink] "
                    f"at (axis cs:{v:.12g},{y:.2f}) {{{txt}}};"
                )
            lines.append(
                f"\\addplot[xbar,bar width=6pt,bar shift=0pt,draw=none,fill={backend}] "
                "coordinates {" + " ".join(coords) + "};"
            )
        lines.extend(notes)

    lines.extend([
        r"\end{groupplot}",
        r"\end{tikzpicture}",
        r"\end{center}",
        r"{\footnotesize\color{muted} " + foot + r"\par}",
        r"\end{minipage}",
        r"\end{document}",
    ])
    compile_tex(name, "\n".join(lines))


def main() -> None:
    render_planner()
    table = read_backend_summary()
    render_backends(
        table, "backends", 0, 1000.0,
        "Eight-query saved-plan session time (single thread)",
        "Median wall time over eight paired blocks in fresh processes with one thread per backend.",
        "Session time (s)",
        "All three backends execute identical rotkey.plan v1 JSON files. Horizontal scales differ by application.",
    )
    render_backends(
        table, "memory", 1, 1.0,
        "Peak process resident memory (RSS)",
        "Median high-water mark (ru\\_maxrss) sampled before key serialization across eight fresh processes.",
        "Peak process RSS (MiB)",
        "Includes runtime overhead, context, rotation keys, masks, and live ciphertexts. Horizontal scales differ by application.",
    )
    subprocess.run(["pdfunite", "planner.pdf", "backends.pdf", "memory.pdf", "plots.pdf"], check=True)


if __name__ == "__main__":
    main()
