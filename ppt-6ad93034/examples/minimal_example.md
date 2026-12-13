# Minimal Usage Example (Synthetic Demonstration Only)

> **Notice**: This document illustrates the end-to-end interface using a **synthetic demonstration case (`SYN-SLIDES`)**. It is **not** a formal test case or official answer.

## 1. Example Runtime Inputs (`/input/`)

- `/input/case.json`:
```json
{
  "case_id": "SYN-SLIDES",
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

- `/input/artifacts/slide-workorder.json`:
```json
{
  "mode": "generate",
  "audience": "Peer conference reviewers",
  "language": "en",
  "target_slide_count": 3,
  "duration_minutes": 4,
  "template_path": "artifacts/target-template.pptx"
}
```

- `/input/material.json`: Contains sections (`SEC_01` motivation, `SEC_02` method, `SEC_03` results), one table (`TBL_01`), and one real PNG figure (`artifacts/fig_ablation.png`).

## 2. Exact Invocation Commands

```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
mkdir -p /app/work/snapshots /app/work/extracted_figures /app/output/previews

# Step 1: Inspect contract, layouts, and sandbox tools
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --input-dir /input --work-dir /app/work --out /app/work/case_profile.json

# Step 2: Extract text, tables, and real image metadata
python3 "$SKILL_DIR/scripts/extract_assets.py" \
  --input-dir /input --work-dir /app/work --out /app/work/evidence_index.json

# Step 3: Build native PPTX from /app/work/deck_spec.json
python3 "$SKILL_DIR/scripts/build_or_edit_deck.py" \
  --spec /app/work/deck_spec.json \
  --profile /app/work/case_profile.json \
  --out-pptx /app/output/presentation.pptx \
  --work-dir /app/work

# Step 4: Advisory OOXML audit + LibreOffice PDF & PNG previews
python3 "$SKILL_DIR/scripts/render_and_audit.py" \
  --pptx /app/output/presentation.pptx \
  --pdf-out /app/output/presentation.pdf \
  --previews-dir /app/output/previews \
  --profile /app/work/case_profile.json \
  --spec /app/work/deck_spec.json \
  --diff-log /app/work/diff_log.json \
  --out /app/work/audit_report.json

# Step 5: Emit result.json and Markdown verification companions
python3 "$SKILL_DIR/scripts/emit_result.py" \
  --profile /app/work/case_profile.json \
  --spec /app/work/deck_spec.json \
  --evidence /app/work/evidence_index.json \
  --diff-log /app/work/diff_log.json \
  --audit /app/work/audit_report.json \
  --output-dir /app/output
```

## 3. Illustrative `/app/work/deck_spec.json` (Synthetic Example)

```json
{
  "case_id": "SYN-SLIDES",
  "mode": "generate",
  "title": "Low-Pressure Membrane Separation Benchmark",
  "audience": "Peer conference reviewers",
  "language": "en",
  "target_slide_count": 3,
  "total_duration_minutes": 4,
  "change_summary": "Initial 3-slide conference overview inheriting target-template.pptx.",
  "slides": [
    {
      "slide_id": "S01",
      "action": "create",
      "layout_index": 0,
      "narrative_role": "title",
      "claim": "Title and presenter metadata.",
      "title": "Low-Pressure Membrane Separation Benchmark",
      "subtitle": "Synthetic Demo Study | Conference Brief (4 min)",
      "speaker_notes": "Introduce scope and 4-minute structure.",
      "duration_seconds": 30,
      "evidence_refs": [{"source_id": "MAT_S01", "location": "material.json:title"}]
    },
    {
      "slide_id": "S02",
      "action": "create",
      "layout_index": 1,
      "narrative_role": "key_result",
      "claim": "Modified membrane raises selectivity by 18.4% without flux loss.",
      "title": "Surface Crosslinking Raises Selectivity by 18.4%",
      "bullets": [
        {"bold_prefix": "Selectivity:", "text": "CO2/N2 rises from 32.6 to 38.6 at 298 K (Table 1)."},
        {"bold_prefix": "Permeance:", "text": "Maintained at 112 +/- 4 GPU under 0.2 MPa feed."}
      ],
      "figure": {
        "path": "artifacts/fig_ablation.png",
        "caption": "Fig. 1: Selectivity vs permeance across crosslinking durations.",
        "source_ref": "INPUT_FIG_01",
        "handling": "original_figure"
      },
      "speaker_notes": "Walk through Fig. 1 left-to-right and emphasize zero flux penalty.",
      "duration_seconds": 120,
      "evidence_refs": [
        {"source_id": "TBL_01", "location": "Table 1", "exact_quote_or_value": "32.6 -> 38.6, 112 +/- 4 GPU"},
        {"source_id": "INPUT_FIG_01", "location": "artifacts/fig_ablation.png"}
      ]
    },
    {
      "slide_id": "S03",
      "action": "create",
      "layout_index": 1,
      "narrative_role": "limitations",
      "claim": "Long-term humid-gas aging (>100 h) remains untested.",
      "title": "Boundaries & Next Experimental Validation",
      "bullets": [
        {"bold_prefix": "Scope limit:", "text": "Dry binary gas tests only; humid plasticization not measured."},
        {"bold_prefix": "Next step:", "text": "300-hour stability run under 5% H2O feed."}
      ],
      "callout": "Takeaway: Verified 18.4% selectivity gain under dry 0.2 MPa conditions; humid durability pending.",
      "speaker_notes": "Close with transparent scope boundaries and invite reviewer questions.",
      "duration_seconds": 90,
      "evidence_refs": [
        {"source_id": "SEC_03", "location": "material.json:limitations"}
      ]
    }
  ]
}
```

## 4. Illustrative `/app/output/result.json` Excerpt (Synthetic Example)

```json
{
  "case_id": "SYN-SLIDES",
  "status": "completed",
  "editable_source": {
    "path": "/app/output/presentation.pptx",
    "exists": true,
    "mode": "generate",
    "slide_count": 3,
    "master_preserved": true
  },
  "export_artifact": {
    "pdf_path": "/app/output/presentation.pdf",
    "pdf_exists": true,
    "pdf_pages": 3,
    "preview_pngs": [
      "/app/output/previews/slide-01.png",
      "/app/output/previews/slide-02.png",
      "/app/output/previews/slide-03.png"
    ],
    "renderer_backend": "libreoffice"
  },
  "content_map": ["... 3 slide objects with claim, duration, notes, and evidence_refs ..."],
  "compliance_checks": {
    "slide_count_match": true,
    "template_inheritance": true,
    "export_verified": true
  },
  "exceptions": []
}
```
