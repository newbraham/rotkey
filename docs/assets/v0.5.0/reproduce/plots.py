#!/usr/bin/env python3

import csv
import math
from pathlib import Path
import subprocess


APPS = {"field": "Hubble (8,192 slots)", "turbine": "Turbine (16,384 slots)"}
PLANNERS = {
    "joint": "Joint (v0.3)",
    "cost": "Cost (v0.4)",
    "fast": "Fast",
    "adaptive": "Adaptive",
    "hoisted": "Hoisted",
    "direct": "Direct + hoisting",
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
    plans = {}
    with Path("summary.csv").open(newline="", encoding="utf-8") as source:
        rows = csv.DictReader(source)
        required = {"app", "budget", "planner", "total_ms", "key_bytes"}
        if not required.issubset(rows.fieldnames or []):
            raise ValueError("summary.csv is missing required columns")
        for row in rows:
            key = row["app"], row["budget"], row["planner"]
            if key[0] not in APPS or key[1] not in BUDGETS or key[2] not in PLANNERS:
                raise ValueError(f"Unknown case or planner: {key}")
            if key in plans:
                raise ValueError(f"Duplicate plan: {key}")
            values = float(row["total_ms"]), float(row["key_bytes"])
            if any(not math.isfinite(value) or value < 0 for value in values):
                raise ValueError(f"Invalid measurement: {key}")
            plans[key] = values
    return plans


def render(plans, name, metric, divisor, title, description, xlabel):
    labels = ",".join(PLANNERS.values())
    lines = [
        PREAMBLE,
        r"{\Large\bfseries " + title + r"}\par\smallskip",
        r"{\small\color{muted} " + description + r"\par}",
        r"\medskip\small",
        r"\textcolor{wide}{\rule{3mm}{2mm}}\, Wide budget\qquad"
        r"\textcolor{tight}{\rule{3mm}{2mm}}\, Tight budget\par\medskip",
        r"\begin{center}",
        r"\begin{tikzpicture}",
        r"\begin{groupplot}[",
        r"group style={group size=2 by 1,horizontal sep=10mm,yticklabels at=edge left},",
        r"width=6.8cm,height=7.4cm,scale only axis,",
        r"xmin=0,ymin=-0.5,ymax=5.5,y dir=reverse,ytick={0,1,2,3,4,5},",
        f"yticklabels={{{labels}}},",
        r"axis x line*=bottom,axis y line*=left,axis line style={draw=muted!70},",
        r"xmajorgrids,ymajorgrids=false,grid style={draw=grid},tick align=outside,ytick style={draw=none},",
        r"xticklabel style={font=\small,/pgf/number format/fixed,"
        r"/pgf/number format/precision=3},",
        r"yticklabel style={font=\small},title style={font=\bfseries},",
        r"xlabel style={font=\small},scaled x ticks=false,clip=false,",
        r"xlabel={" + xlabel + r"}]",
    ]
    for app, heading in APPS.items():
        values = {
            (budget, planner): values[metric] / divisor
            for (case, budget, planner), values in plans.items()
            if case == app
        }
        highest = max(values.values(), default=0)
        xmax = highest * 1.30 if highest else 1
        lines.append(f"\\nextgroupplot[title={{{heading}}},xmax={xmax:g}]")
        annotations = []
        for budget, offset in BUDGETS.items():
            coords = []
            for index, planner in enumerate(PLANNERS):
                y = index + offset
                value = values.get((budget, planner))
                if value is None:
                    annotations.append(
                        f"\\node[anchor=west,font=\\scriptsize\\itshape,text=muted] "
                        f"at (axis cs:0,{y:.2f}) {{N/A}};"
                    )
                    continue
                coords.append(f"({value:.12g},{y:.2f})")
                label = f"{value:,.3f}".rstrip("0").rstrip(".")
                if value > 0 and label == "0":
                    label = f"{value:.3g}"
                annotations.append(
                    f"\\node[anchor=west,font=\\scriptsize,text=ink] "
                    f"at (axis cs:{value:.12g},{y:.2f}) {{{label}}};"
                )
            if coords:
                lines.append(
                    f"\\addplot[xbar,bar width=7pt,bar shift=0pt,draw=none,fill={budget}] "
                    "coordinates {" + " ".join(coords) + "};"
                )
        lines.extend(annotations)
    lines.extend([
        r"\end{groupplot}",
        r"\end{tikzpicture}",
        r"\end{center}",
        r"{\footnotesize\color{muted} N/A means the direct plan exceeded the key budget. "
        r"Horizontal scales may differ by application.\par}",
        r"\end{minipage}",
        r"\end{document}",
    ])
    Path(f"{name}.tex").write_text("\n".join(lines) + "\n", encoding="utf-8")
    subprocess.run(["pdflatex", "-interaction=nonstopmode", "-halt-on-error", f"{name}.tex"], check=True)
    subprocess.run(["pdftoppm", "-r", "220", "-png", "-singlefile", f"{name}.pdf", name], check=True)


def main():
    plans = read_summary()
    render(
        plans, "overview", 0, 1000,
        "Total session time",
        "Median elapsed time for planning, setup and all eight queries. "
        "Excludes prior v0.4 profile calibration.",
        "Total session time (s)",
    )
    render(
        plans, "savings", 1, 1024**2,
        "Serialized rotation key size",
        "Median size of the OpenFHE binary key data. The budgets limit estimated key memory.",
        "Rotation key size (MiB)",
    )
    subprocess.run(["pdfunite", "overview.pdf", "savings.pdf", "plots.pdf"], check=True)


if __name__ == "__main__":
    main()
