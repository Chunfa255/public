# `sci-artwork-export-preflight` (S06｜科研绘图·规范导出与文件检查 v2)

Standardized Matplotlib `make_figure()` artwork exporter (`TIFF` / `PDF` / `EPS`) and independent real-file preflight toolkit for Bohrium Playground challenge `challenge-aa714625`.

## Directory Layout

- `SKILL.md` — Main 5-step Harbor Agent workflow (`inspect_case` -> `export_artwork` -> bounded visual remediation -> `audit_output`).
- `export_artwork.py` — Required CLI entrypoint: `python3 export_artwork.py <requirements.json> <plot_script.py> <output_dir>`.
- `scripts/inspect_case.py` — Reads `/input/case.json`, `task.md`, candidate requirement/script inputs, and runtime tools.
- `scripts/spec_utils.py` — Deep-nested requirement JSON normalizer and unit converter.
- `scripts/figure_export.py` — Headless `make_figure()` loader, font/CJK/linewidth/colorbar-safe transparency adapter, anti-clipping layout fitter, and TIFF/PDF/EPS exporter.
- `scripts/preflight_inspect.py` — Independent on-disk TIFF/PDF/EPS inspector (`pymupdf` + Poppler fallback + Ghostscript optional EPS/CMYK support).
- `scripts/audit_output.py` — Contract builder & non-blocking auditor verifying `case_id`, `output_contract`, `preflight.json`, and deliverable integrity.
- `references/spec_and_preflight_guide.md` — Field alias mappings and preflight contract guide.
- `SUBMISSION.md` & `GITHUB_URL.txt` — Contest overview and public repository link.

## Quick Usage

```bash
python3 scripts/inspect_case.py --case /input/case.json --task /input/task.md --input-dir /input --out /app/work/case_brief.json
python3 export_artwork.py /input/requirements.json /input/plot.py /app/output --preview /app/work/preview.png --case /input/case.json --write-result
python3 scripts/audit_output.py --output-dir /app/output --case /input/case.json --out /app/work/audit_report.json
```
