#!/usr/bin/env python3

import csv
import math
from pathlib import Path
import subprocess


APPS = {
    "moon": "Lunar LoG 5x5 (8,192 slots)",
    "energy": "Appliances Energy 2-stage (16,384 slots)",
}
VARIANTS = {
    "manual-cpp": "Manual C++",
    "rotkey-py-hoisted": "rotkey Py (hoisted)",
    "rotkey-cpp-hoisted": "rotkey C++ (hoisted)",
    "rotkey-py-fast": "rotkey Py (fast)",
    "rotkey-cpp-fast": "rotkey C++ (fast)",
}
BUDGETS = {"wide": -0.17, "tight": 0.17}

PREAMBLE = r"""\documentclass[border=5mm]{standalone}
\usepackage[T1]{fontenc}
\usepackage{lmodern}
\usepackage{pgfplots}
\usepgfplotslibrary{groupplots}
\pgfplotsset{compat=1.18}
\definecolor{wide}{HTML}{8796A6}
\definecolor{tight}{HTML}{00877F}
\definecolor{ink}{HTML}{253747}
\definecolor{muted}{HTML}{526579}
\definecolor{grid}{HTML}{DFE5EA}
\begin{document}
\begin{minipage}{18cm}
\sffamily\color{ink}
"""


def read_summary():
    table = {}
    with Path("summary.csv").open(newline="", encoding="utf-8") as source:
        rows = csv.DictReader(source)
        required = {"app", "budget", "variant", "saved_total_ms", "peak_mib", "key_bytes"}
        if not required.issubset(rows.fieldnames or []):
            raise ValueError("summary.csv is missing required columns")
        for row in rows:
            key = row["app"], row["budget"], row["variant"]
            if key[0] not in APPS or key[1] not in BUDGETS or key[2] not in VARIANTS:
                raise ValueError(f"Unknown case or variant: {key}")
            values = (
                float(row["saved_total_ms"]),
                float(row["peak_mib"]),
                float(row["key_bytes"]),
            )
            if any(not math.isfinite(v) or v < 0 for v in values):
                raise ValueError(f"Invalid value in {key}")
            table[key] = values
    return table


def render(table, name, metric, divisor, title, description, xlabel, footnote):
    labels = ",".join(VARIANTS.values())
    lines = [
        PREAMBLE,
        r"{\Large\bfseries " + title + r"}\par\smallskip",
        r"{\small\color{muted} " + description + r"\par}",
        r"\medskip\small",
        r"\textcolor{wide}{\rule{3mm}{2mm}}\, Wide key budget\qquad"
        r"\textcolor{tight}{\rule{3mm}{2mm}}\, Tight key budget\par\medskip",
        r"\begin{center}",
        r"\begin{tikzpicture}",
        r"\begin{groupplot}[",
        r"group style={group size=2 by 1,horizontal sep=10mm,yticklabels at=edge left},",
        r"width=6.6cm,height=6.6cm,scale only axis,",
        r"xmin=0,ymin=-0.5,ymax=4.5,y dir=reverse,ytick={0,1,2,3,4},",
        f"yticklabels={{{labels}}},",
        r"axis x line*=bottom,axis y line*=left,axis line style={draw=muted!70},",
        r"xmajorgrids,ymajorgrids=false,grid style={draw=grid},tick align=outside,ytick style={draw=none},",
        r"xticklabel style={font=\small,/pgf/number format/fixed,/pgf/number format/precision=3},",
        r"yticklabel style={font=\small},title style={font=\bfseries},",
        r"xlabel style={font=\small},scaled x ticks=false,clip=false,",
        r"xlabel={" + xlabel + r"}]",
    ]
    for app, heading in APPS.items():
        values = {
            (budget, variant): vals[metric] / divisor
            for (case, budget, variant), vals in table.items()
            if case == app
        }
        highest = max(values.values(), default=0)
        xmax = highest * 1.28 if highest else 1
        lines.append(f"\\nextgroupplot[title={{{heading}}},xmax={xmax:g}]")
        annotations = []
        for budget, offset in BUDGETS.items():
            coords = []
            for index, variant in enumerate(VARIANTS):
                y = index + offset
                val = values[(budget, variant)]
                coords.append(f"({val:.12g},{y:.2f})")
                label = f"{val:,.2f}".rstrip("0").rstrip(".")
                annotations.append(
                    f"\\node[anchor=west,font=\\scriptsize,text=ink] "
                    f"at (axis cs:{val:.12g},{y:.2f}) {{{label}}};"
                )
            lines.append(
                f"\\addplot[xbar,bar width=7.5pt,bar shift=0pt,draw=none,fill={budget}] "
                "coordinates {" + " ".join(coords) + "};"
            )
        lines.extend(annotations)
    lines.extend([
        r"\end{groupplot}",
        r"\end{tikzpicture}",
        r"\end{center}",
        r"{\footnotesize\color{muted} " + footnote + r"\par}",
        r"\end{minipage}",
        r"\end{document}",
    ])
    Path(f"{name}.tex").write_text("\n".join(lines) + "\n", encoding="utf-8")
    subprocess.run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", f"{name}.tex"], check=True)
    subprocess.run(["pdftoppm", "-r", "220", "-png", "-singlefile", f"{name}.pdf", name], check=True)


def main():
    table = read_summary()
    render(
        table, "execution", 0, 1000.0,
        "Eight-query session time (saved plan)",
        "Median wall time over eight paired blocks in fresh processes on four OpenMP threads (OpenFHE 1.6.1).",
        "Session time (s)",
        "Saved-plan sessions read a pre-exported rotkey.plan v1 file without starting Python in C++. "
        "Horizontal scales differ by application.",
    )
    render(
        table, "memory", 1, 1.0,
        "Peak process resident memory (RSS)",
        "Median high-water mark (ru\\_maxrss) sampled before key serialization across eight fresh processes.",
        "Peak process RSS (MiB)",
        "Includes runtime overhead, context, rotation keys, masks, and live ciphertexts. "
        "Horizontal scales differ by application.",
    )
    subprocess.run(["pdfunite", "execution.pdf", "memory.pdf", "plots.pdf"], check=True)


if __name__ == "__main__":
    main()
