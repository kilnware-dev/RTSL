# RTSL Specification

The working draft is written in LaTeX. `main.tex` assembles the clauses; `rtsl-spec.sty` follows the Cinnabar specification typography.

Build outside the repository. From this directory in PowerShell:

    $outdir = Join-Path $env:TEMP 'rtsl-spec'
    New-Item -ItemType Directory -Force $outdir | Out-Null
    latexmk -pdf -interaction=nonstopmode -halt-on-error "-outdir=$outdir" main.tex
