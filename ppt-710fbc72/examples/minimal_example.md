# Minimal Usage Example (Illustrative Only)

> **Note**: The inputs, filenames, and outputs below are **illustrative minimal examples** demonstrating the CLI interface and end-to-end workflow. They are **not** formal test cases or benchmark scores.

---

## 1. Illustrative Input Directory (`/input`)

```text
/input/
├── case.json              # Declares case_id, target template, paper/deck inputs, slide count, output_contract
├── task.md                # Audience, talk duration, visual/formatting constraints
├── target_template.pptx   # Official master/layout-based 16:9 template
├── draft_old_4x3.pptx     # Optional existing deck to migrate into target_template.pptx
└── source_paper.pdf       # Original paper for fact/figure/table verification
```

---

## 2. Step-by-Step Invocation Commands

```bash
SKILL_DIR="${SKILL_DIR:-/skills/weekly-skill}"
mkdir -p /app/work /app/output/previews

# Step 1: Inspect case contract, inputs, and installed fonts/tools
python3 "$SKILL_DIR/scripts/inspect_case.py" \
  --case /input/case.json --task /input/task.md --input-dir /input \
  --out /app/work/case_brief.json

# Step 2: Inspect target template master/layouts, source deck, and source paper
python3 "$SKILL_DIR/scripts/inspect_materials.py" \
  --template /input/target_template.pptx \
  --source-deck /input/draft_old_4x3.pptx \
  --paper /input/source_paper.pdf \
  --out-dir /app/work/materials

# Step 3: Author /app/work/deck_spec.json from case_brief + materials, then build editable PPTX
python3 "$SKILL_DIR/scripts/build_deck.py" \
  --template /input/target_template.pptx \
  --profile /app/work/materials/template_profile.json \
  --spec /app/work/deck_spec.json \
  --rules "$SKILL_DIR/resources/layout_rules.json" \
  --out /app/output/presentation.pptx \
  --manifest /app/work/build_manifest.json

# Step 4: Render PDF & per-slide PNG previews and check PDF font substitution
python3 "$SKILL_DIR/scripts/render_deck.py" \
  --pptx /app/output/presentation.pptx \
  --pdf /app/output/presentation.pdf \
  --previews-dir /app/output/previews \
  --report /app/work/render_report.json \
  --dpi 150

# Step 5: Write /app/output/result.json and run non-blocking XML + visual + contract audit
python3 "$SKILL_DIR/scripts/audit_output.py" \
  --pptx /app/output/presentation.pptx \
  --template /input/target_template.pptx \
  --manifest /app/work/build_manifest.json \
  --render-report /app/work/render_report.json \
  --previews-dir /app/output/previews \
  --result /app/output/result.json \
  --case /input/case.json \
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
      "title": "Hollow Porous Catalysts for High-Current CO2 Reduction",
      "subtitle": "Example Authors | Academic Seminar (10 min)",
      "notes": "Introduce the motivation and core Faradaic efficiency breakthrough.",
      "source_refs": ["paper:p01_b001"]
    },
    {
      "slide_id": "S02",
      "layout_role": "two_column",
      "title": "Hollow Shell Geometry Doubles Active-Site Accessibility",
      "left_column": {
        "heading": "Key Structural Findings",
        "bullets": [
          {"text": "BET surface area increases from 310 to 685 m^2/g.", "level": 0, "bold_prefix": "Porosity:"},
          {"text": "CO Faradaic efficiency reaches 94.2% at 300 mA/cm^2.", "level": 0, "bold_prefix": "Performance:"}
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
    "master_inherited_slides": 2,
    "max_aspect_distortion_pct": 0.0,
    "notes_coverage": "2/2",
    "pdf_page_count_match": true,
    "pdf_font_substitutions": []
  },
  "warnings": [
    {
      "slide": 2,
      "code": "placeholder_fallback_used",
      "message": "Right column picture placed in safe content box because target layout had no PICTURE placeholder."
    }
  ],
  "fix_hints": []
}
```
