# Minimal Usage Example (Illustrative Only)

> **Note**: The inputs, filenames, and outputs below are **illustrative minimal examples** demonstrating the CLI interface and end-to-end workflow. They are **not** formal test cases or benchmark scores.

---

## 1. Illustrative Input Directory (`/input`)

```text
/input/
├── case.json              # Declares case_id, target template, paper/deck inputs, slide count, output_contract
├── task.md                # Audience, talk duration, visual/formatting constraints
├── target_template.pptx   # Official master/layout-based 16:9 template (or .potx)
├── draft_old_4x3.pptx     # Optional existing deck to migrate into target_template.pptx
└── source_paper.pdf       # Original paper for fact/figure/table verification
```

---

## 2. Step-by-Step Invocation Commands

```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
mkdir -p /app/work/materials /app/output/previews

# Step 1: Inspect case contract, workorders, inputs, and installed fonts/tools
python3 -B "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json

# Step 2: Inspect target template master/layouts/themes/logos, source deck, and source paper
python3 -B "$SKILL_DIR/scripts/inspect_materials.py" \
  --template /input/target_template.pptx \
  --source-deck /input/draft_old_4x3.pptx \
  --paper /input/source_paper.pdf \
  --out-dir /app/work/materials

# Step 3: Author /app/work/deck_spec.json from case_brief + materials, then build editable PPTX
python3 -B "$SKILL_DIR/scripts/build_deck.py" \
  --template /input/target_template.pptx \
  --profile /app/work/materials/template_profile.json \
  --spec /app/work/deck_spec.json \
  --rules "$SKILL_DIR/resources/layout_rules.json" \
  --out /app/output/presentation.pptx \
  --manifest /app/work/build_manifest.json

# Step 4: Render PDF & per-slide PNG previews and check actively used PDF fonts
python3 -B "$SKILL_DIR/scripts/render_deck.py" \
  --pptx /app/output/presentation.pptx \
  --pdf /app/output/presentation.pdf \
  --previews-dir /app/output/previews \
  --report /app/work/render_report.json \
  --dpi 150

# Step 5a: Run non-blocking XML + contrast + placeholder + visual audit on the built deck
python3 -B "$SKILL_DIR/scripts/audit_output.py" \
  --pptx /app/output/presentation.pptx \
  --template /input/target_template.pptx \
  --manifest /app/work/build_manifest.json \
  --render-report /app/work/render_report.json \
  --previews-dir /app/output/previews \
  --rules "$SKILL_DIR/resources/layout_rules.json" \
  --out /app/work/audit_report.json

# Step 5b: Emit contract-compliant /app/output/result.json using real audit results (+ evidence_map.md, change_log.md)
python3 -B "$SKILL_DIR/scripts/emit_result.py" \
  --case /input/case.json \
  --case-brief /app/work/case_brief.json \
  --spec /app/work/deck_spec.json \
  --manifest /app/work/build_manifest.json \
  --render-report /app/work/render_report.json \
  --audit /app/work/audit_report.json \
  --output-dir /app/output

# Step 5c: Confirm final /app/output/result.json satisfies every /input/case.json output_contract field
python3 -B "$SKILL_DIR/scripts/audit_output.py" \
  --pptx /app/output/presentation.pptx \
  --template /input/target_template.pptx \
  --manifest /app/work/build_manifest.json \
  --render-report /app/work/render_report.json \
  --previews-dir /app/output/previews \
  --result /app/output/result.json \
  --case /input/case.json \
  --rules "$SKILL_DIR/resources/layout_rules.json" \
  --out /app/work/audit_report.json
```

---

## 3. Illustrative `deck_spec.json` Snippet (Example)

```json
{
  "deck_title": "Example: Porous Catalyst Study",
  "footer_text": "Example Lab | Catalysis Seminar",
  "show_slide_numbers": true,
  "slides": [
    {
      "slide_id": "S01",
      "layout_role": "cover",
      "narrative_role": "cover",
      "duration_seconds": 30,
      "title": "Hollow Porous Catalysts for High-Current CO2 Reduction",
      "subtitle": "Example Authors | Academic Seminar (10 min)",
      "notes": "Introduce the motivation and core Faradaic efficiency breakthrough.",
      "source_refs": ["paper:p01_b001"]
    },
    {
      "slide_id": "S02",
      "layout_role": "two_column",
      "narrative_role": "results",
      "duration_seconds": 90,
      "title": "Hollow Shell Geometry Doubles Active-Site Accessibility",
      "left_column": {
        "heading": "Key Structural Findings",
        "bullets": [
          {"text": "BET surface area increases from 310 to 685 m^2/g.", "level": 0, "bold_prefix": "Porosity:"},
          {"text": "CO Faradaic efficiency reaches 94.2% at 300 mA/cm^2 (Fig. 2).", "level": 0, "bold_prefix": "Performance:"}
        ]
      },
      "right_column": {
        "figures": [
          {
            "fig_id": "Fig. 2",
            "path": "/app/work/materials/extracted_assets/pdf_p03_img01.png",
            "caption": "Fig. 2: Faradaic efficiency vs. current density (Source: Paper p.3)."
          }
        ]
      },
      "notes": "Point to the high-current stability plateau in Fig. 2.",
      "source_refs": ["paper:p03_b006", "paper:p03_fig2"]
    }
  ]
}
```

---

## 4. Illustrative `audit_report.json` Summary (Example)

```json
{
  "passed": true,
  "error_count": 0,
  "warning_count": 1,
  "summary": {
    "slide_count": 2,
    "template_dimensions_match": true,
    "theme_inheritance_match": true,
    "master_inheritance_verified": true,
    "master_inherited_slides": 2,
    "max_aspect_distortion_pct": 0.0,
    "notes_coverage": "2/2",
    "pdf_page_count_match": true,
    "pdf_font_substitutions": ["Calibri"]
  },
  "warnings": [
    {
      "slide": 0,
      "code": "pdf_font_substitution",
      "message": "Actively used font 'Calibri' was substituted during PDF export."
    }
  ],
  "fix_hints": [
    "Set preferred_latin_font / preferred_cjk_font in deck_spec.json to fonts reported by inspect_case.py (fc-list) and document the fallback in change_records."
  ]
}
```
