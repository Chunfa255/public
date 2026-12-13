# Minimal End-to-End Example (Synthetic Illustration Only)

> **Notice**: All inputs, numbers, and outputs below are a **synthetic example** illustrating the Skill interface and workflow. They do **not** represent any official Harbor test case or formal evaluation result.

## 1. Synthetic Input Directory (`/input`)
```text
/input/
├── case.json
├── task.md
├── paper.pdf
└── artifacts/
    ├── slide-workorder.json
    └── target-template.pptx
```

Example `/input/case.json`:
```json
{
  "case_id": "SYN-PAPER2PPT-01",
  "audience": "domain_peers",
  "duration_minutes": 8,
  "slide_count": 6,
  "output_contract": [
    "case_id",
    "status",
    "editable_source",
    "export_artifact",
    "content_map",
    "compliance_checks",
    "exceptions"
  ]
}
```

## 2. CLI Invocation Sequence
```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
mkdir -p /app/work /app/output

# Step 1: Inspect case contract, template layouts, and fonts
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json

# Step 2: Extract paper digest, figure/table registries, and figure crops
python3 "$SKILL_DIR/scripts/extract_paper.py" /input/paper.pdf \
  --out-dir /app/work/paper --dpi 200

# Step 3: Write /app/work/deck_plan.json and build editable PPTX inheriting target-template.pptx
python3 "$SKILL_DIR/scripts/build_deck.py" \
  --plan /app/work/deck_plan.json \
  --template /input/artifacts/target-template.pptx \
  --paper-index /app/work/paper/paper_index.json \
  --out /app/output/presentation.pptx \
  --report /app/work/build_report.json

# Step 4: Export PDF + slide PNG previews and inspect layout/font compliance
python3 "$SKILL_DIR/scripts/render_and_inspect.py" \
  --pptx /app/output/presentation.pptx \
  --out-pdf /app/output/presentation.pdf \
  --preview-dir /app/output/previews \
  --contact-sheet /app/work/previews_contact_sheet.png \
  --out-report /app/work/render_report.json

# Step 5: Write /app/output/result.json and run advisory compliance audit
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --result /app/output/result.json \
  --case /input/case.json \
  --pptx /app/output/presentation.pptx \
  --paper-index /app/work/paper/paper_index.json \
  --render-report /app/work/render_report.json \
  --out /app/work/audit_report.json
```

## 3. Sample `deck_plan.json` Snippet (Synthetic)
```json
{
  "mode": "create",
  "keep_existing_slides": false,
  "slides": [
    {
      "role": "figure_focus",
      "layout_index": 1,
      "title": "Membrane Flux Doubles at 353 K Without Selectivity Loss",
      "bullets": [
        {"lead": "Throughput gain", "text": "Permeance rises from 42.1 to 86.4 GPU at 353 K (Fig. 2)."},
        {"lead": "Selectivity retained", "text": "CO2/N2 separation factor stays at 38.5 ± 1.2 (Table 1)."},
        {"lead": "Boundary condition", "text": "Measured under dry feed at 2.0 bar; humid feed degrades flux by 11%."}
      ],
      "figure": {
        "figure_id": "Fig. 2",
        "caption": "Fig. 2 (p.4, Experimental Data): CO2 permeance (GPU) vs. temperature (298–373 K) at 2.0 bar.",
        "visual_kind": "experimental_data_plot"
      },
      "takeaway": "Source: Fig. 2 & Table 1 [p04_b008, p04_b011]",
      "speaker_notes": {
        "transition": "Having reviewed the pore-engineering synthesis, let us examine measured transport performance.",
        "emphasis": "Highlight the flat selectivity curve above 333 K, which directly addresses the Robeson trade-off.",
        "conditions_or_limitations": "All curves shown are dry binary gas feeds; wet-gas durability beyond 72 h remains untested.",
        "qa_backup": "If asked about measurement error, cite n=3 membrane coupons reported in Section 3.1 [p04_b006].",
        "timing": "75s"
      },
      "sources": [
        {"block_id": "p04_b008", "page": 4, "section": "3.1 Gas Permeation", "ref": "Fig. 2"}
      ]
    }
  ]
}
```

## 4. Sample `/app/output/result.json` (Synthetic)
```json
{
  "case_id": "SYN-PAPER2PPT-01",
  "status": "completed",
  "editable_source": "/app/output/presentation.pptx",
  "export_artifact": {
    "pdf": "/app/output/presentation.pdf",
    "previews": [
      "/app/output/previews/slide_01.png",
      "/app/output/previews/slide_02.png"
    ]
  },
  "content_map": [
    {
      "slide_number": 4,
      "claim": "Membrane flux doubles at 353 K without selectivity loss",
      "paper_refs": ["Fig. 2 (p.4, experimental_data_plot)", "Table 1 (p.4)", "block p04_b008"],
      "speaker_notes_role": "Dry-feed conditions, wet-feed caveat (-11%), n=3 error bar Q&A backup"
    }
  ],
  "compliance_checks": {
    "template_master_preserved": true,
    "slide_count": 6,
    "geometry_issues": 0,
    "invalid_figure_citations": 0
  },
  "exceptions": [],
  "sources": [
    {"slide_number": 4, "page": 4, "block_id": "p04_b008", "ref": "Fig. 2"}
  ],
  "uncertainty": [],
  "change_records": [
    "Inherited target-template.pptx slide master, theme palette, and footer placeholders.",
    "Exported presentation.pdf via LibreOffice headless and verified zero text overflow or overlap across 6 slides."
  ]
}
```
