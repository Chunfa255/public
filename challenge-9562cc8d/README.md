# `sci-data-viz` — Publication-Grade Scientific Data Visualization Skill

A lightweight, deterministic, 5-script skill for turning tabular (`CSV`, `TSV`, `JSON`, `Excel`, `Parquet`) and `SQLite` scientific datasets into verifiable, journal-ready figures (`PNG >= 300 DPI` + vector `PDF`/`SVG`), standalone figure captions, data-to-visual manifests, and reproducible plotting scripts.

## Repository Layout

| Path | Role |
| :--- | :--- |
| `SKILL.md` | Agent execution contract and 5-step workflow |
| `SUBMISSION.md` | Challenge summary (好任务 / 好作品 / 好效果) |
| `GITHUB_URL.txt` | Public GitHub repository link |
| `resources/viz_rules.json` | Chart selection matrix, anti-patterns, journal presets, Okabe-Ito palettes, CJK font fallback list |
| `resources/output_contract.json` | Reference envelope schema for `result.json` and `*_manifest.json` |
| `examples/minimal_example.md` | Self-contained minimal walkthrough with embedded sample data and clearly marked illustrative output |
| `scripts/inspect_case.py` | Step 1: Profiles `case.json`, `task.md`, CSV/TSV/JSON/SQLite tables, sentinels, duplicates, units, and installed fonts |
| `scripts/plan_viz.py` | Step 2: Produces chart recommendation, rejected anti-patterns, statistical/encoding spec, and journal export geometry |
| `scripts/viz_kit.py` | Step 3: Reusable Matplotlib publication library (Okabe-Ito + markers/linestyles, CJK fallback, atomic PNG+PDF+SVG export + manifest + caption draft) |
| `scripts/inspect_figure.py` | Step 4: Non-blocking visual & accessibility auditor (edge clipping, DPI/width, whitespace, grayscale + deuteranopia/protanopia simulation, PDF Type 3 / SVG glyph check, manifest reconciliation) |
| `scripts/audit_output.py` | Step 5: Non-blocking deliverable & `output_contract` completeness checker |

## Dependencies & Environment

- **Python**: `>= 3.8` (tested on `3.13.5`)
- **Required packages**: `matplotlib`, `numpy`, `pandas`, `Pillow` (`PIL`), Python standard library (`sqlite3`, `csv`, `json`, `hashlib`)
- **Optional enhanced packages**: `scipy` (Shapiro-Wilk normality check, Welch's t-test, Mann-Whitney U, ANOVA, Kruskal-Wallis, Pearson/Spearman p-values; gracefully degrades if absent), `openpyxl` (Excel), `pyarrow` (Parquet)
- **Installation**:
  ```bash
  pip install matplotlib numpy pandas pillow scipy
  ```

## Supported Journal Export Presets

| Preset | Target Width | Default Height | Min Font | DPI | Vector Fonts |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `nature_single` | `85.0 mm` (`3.35 in`) | `2.65 in` | `7.0 pt` | `300` | TrueType (`42`) / SVG text |
| `nature_1_5` | `120.0 mm` (`4.72 in`) | `3.40 in` | `7.5 pt` | `300` | TrueType (`42`) / SVG text |
| `nature_double` | `175.0 mm` (`6.89 in`) | `4.30 in` | `8.0 pt` | `300` | TrueType (`42`) / SVG text |
| `acs_single` | `82.5 mm` (`3.25 in`) | `2.60 in` | `7.0 pt` | `300` | TrueType (`42`) / SVG text |
| `acs_double` | `178.0 mm` (`7.00 in`) | `4.40 in` | `8.0 pt` | `300` | TrueType (`42`) / SVG text |
| `ieee_single` | `88.9 mm` (`3.50 in`) | `2.70 in` | `7.5 pt` | `300` | TrueType (`42`) / SVG text |
| `report_wide` | `160.0 mm` (`6.30 in`) | `4.20 in` | `8.5 pt` | `300` | TrueType (`42`) / SVG text |

## Quickstart

```bash
python3 scripts/inspect_case.py --case /input/case.json --task /input/task.md --input-dir /input --out /app/work/case_profile.json
python3 scripts/plan_viz.py --profile /app/work/case_profile.json --goal auto --journal nature_double --out /app/work/viz_plan.json
# Write and run /app/output/plot_figures.py importing viz_kit
python3 scripts/inspect_figure.py --image /app/output/fig1.png --vector /app/output/fig1.pdf --vector /app/output/fig1.svg --manifest /app/output/fig1_manifest.json --out /app/work/fig1_inspection.json
python3 scripts/audit_output.py --result /app/output/result.json --case /input/case.json --output-dir /app/output --out /app/work/audit_report.json
```

## Scope, Boundaries & Known Limitations

- **In scope**: Chart selection, visual encoding, statistical/sample-size annotation, standalone captions, colorblind/grayscale checks, reproducible plotting scripts, and publication-grade export for tabular & SQLite scientific data.
- **Out of scope**: Experimental design, power/sample-size calculation, novel statistical model invention, full manuscript writing, or manual bitmap retouching.
- **Limitations**:
  - Pixel-based visual inspection (`inspect_figure.py`) checks edge clipping, canvas density, DPI/dimensions, colorblind/grayscale separation, and vector font embedding, but does not perform OCR-level text collision detection; complex dense multi-panel layouts benefit from visual preview inspection when available.
  - CJK rendering requires at least one CJK TrueType/OpenType font installed in the container; otherwise `viz_kit.py` reports a clear warning so labels can fall back cleanly to ASCII/English without tofu glyphs.
