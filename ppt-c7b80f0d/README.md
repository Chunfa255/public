# Paper to Academic PPT (`paper-to-academic-ppt`)

A reusable, deterministic, and advisory-audited Agent Skill for converting scientific papers into claim-driven, evidence-traceable, template-faithful editable academic presentations (`.pptx`) with separate speaker notes and rendered PDF/PNG verification.

## Directory Layout
```text
.
├── SKILL.md                          # Core Skill instructions for Agent/Harbor execution
├── SUBMISSION.md                     # Challenge submission overview (好任务 / 好作品 / 好效果)
├── README.md                         # Usage, dependencies, architecture, and limitations
├── GITHUB_URL.txt                    # Public GitHub repository link
├── scripts/
│   ├── inspect_case.py               # Contract, workorder, PPTX template/deck, and font probe
│   ├── extract_paper.py              # Reading-order PDF/MD/JSON extraction + figure/table registries
│   ├── build_deck.py                 # Native template-inheriting PPTX builder & starting-deck editor
│   ├── render_and_inspect.py         # LibreOffice PDF/PNG export + geometry/font/visual inspection
│   └── audit_output.py               # Advisory contract, citation, schematic-vs-data, and notes audit
├── resources/
│   ├── deck_plan_schema.json         # Declarative schema for deck_plan.json
│   └── narrative_and_qa_rules.json   # Narrative blueprints, density guardrails, exception matrix
└── examples/
    └── minimal_example.md            # Synthetic end-to-end invocation and schema illustration
```

## Dependencies
- **Python 3.10+**: `python-pptx`, `pymupdf` (`fitz`), `Pillow`, `numpy`, `lxml`
- **System CLI tools (Harbor container preinstalled)**:
  - `soffice` / `libreoffice` (`office-renderer`) for real `.pptx -> .pdf` export
  - `pdftoppm` / `pdftotext` (`pdf-render-tool`, `pdf-text-tool`) as fallback utilities
  - `tesseract` (`ocr-tool`) for scanned/garbled PDF pages
  - `fc-list` (`font-discovery`) for template font availability auditing

## Quick Start
See [SKILL.md](./SKILL.md) for the exact 5-step Harbor runtime workflow and [examples/minimal_example.md](./examples/minimal_example.md) for a complete synthetic invocation example.

```bash
# 1. Inspect input contract, templates, and fonts
python3 scripts/inspect_case.py --case /input/case.json --task /input/task.md --input-dir /input --out /app/work/case_brief.json

# 2. Extract paper digest, figure/table registries, and cropped paper figures
python3 scripts/extract_paper.py /input/paper.pdf --out-dir /app/work/paper --dpi 200

# 3. Build editable PPTX inheriting the real template (or --starting-deck for edit mode)
python3 scripts/build_deck.py --plan /app/work/deck_plan.json --template /input/artifacts/target-template.pptx --paper-index /app/work/paper/paper_index.json --out /app/output/presentation.pptx --report /app/work/build_report.json

# 4. Export PDF + PNG previews and run advisory layout/font inspection
python3 scripts/render_and_inspect.py --pptx /app/output/presentation.pptx --out-pdf /app/output/presentation.pdf --preview-dir /app/output/previews --contact-sheet /app/work/previews_contact_sheet.png --out-report /app/work/render_report.json

# 5. Audit result.json and presentation compliance
python3 scripts/audit_output.py --result /app/output/result.json --case /input/case.json --pptx /app/output/presentation.pptx --paper-index /app/work/paper/paper_index.json --render-report /app/work/render_report.json --out /app/work/audit_report.json
```

## Known Limits & Honesty Policy
- Does not fabricate data for encrypted, corrupted, or unreadable scanned PDFs; reports exact failures in `uncertainty`.
- Does not synthesize fake charts when a paper figure cannot be raster-extracted; inserts an explicit source citation notice and logs the gap.
- Never fakes a PDF export if LibreOffice is absent; explicitly sets `pdf_exported: false` and records the missing renderer.
- All audit checks default to non-blocking advisory exit (`0`) during runtime so execution agents are never trapped in retry loops under step budgets.
