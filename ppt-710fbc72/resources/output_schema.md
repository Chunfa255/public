# Input/Output Contracts (`deck_spec.json` & `result.json`)

This reference documents the authoring schema for `build_deck.py` and the provenance contract assembled by `emit_result.py` for `/app/output/result.json`.

---

## 1. `deck_spec.json` (Input to `build_deck.py` & `emit_result.py`)

Keep `deck_spec.json` concise, factual, free of unfinished tokens (`TODO`/`TBD`/`[placeholder]`), and grounded in IDs from `source_paper.md` / `source_deck.json`.

```json
{
  "deck_title": "Short Presentation Title",
  "footer_text": "Author / Venue | Short Title",
  "show_slide_numbers": true,
  "preserve_theme_fonts": true,
  "preferred_latin_font": null,
  "preferred_cjk_font": null,
  "slides": [
    {
      "slide_id": "S01",
      "layout_role": "cover",
      "layout_idx": null,
      "narrative_role": "cover",
      "duration_seconds": 30,
      "title": "Main Paper or Talk Title",
      "subtitle": "Authors, Affiliation, Venue / Date",
      "claim": "Talk overview and core research contribution",
      "bullets": [],
      "notes": "Opening script covering motivation and talk roadmap.",
      "source_refs": ["paper:p01_b001", "paper:p01_b002"]
    },
    {
      "slide_id": "S02",
      "layout_role": "title_content",
      "narrative_role": "problem",
      "duration_seconds": 75,
      "title": "Takeaway-First Slide Claim",
      "claim": "Takeaway-First Slide Claim",
      "bullets": [
        {"text": "Concise claim grounded in source data (<= 18 words or ~35 CJK chars)", "level": 0, "bold_prefix": "Problem:"},
        {"text": "Supporting quantitative evidence with exact units", "level": 1}
      ],
      "callout": "Bottom takeaway line (optional)",
      "notes": "Detailed verbal explanation, transition, and timing cue.",
      "source_refs": ["paper:p02_b004", "deck:s02"],
      "source_quotes": [
        {"source_file": "paper.pdf", "location": "p02_b004", "quote": "Verbatim supporting excerpt"}
      ]
    },
    {
      "slide_id": "S03",
      "layout_role": "two_column",
      "narrative_role": "results",
      "duration_seconds": 90,
      "title": "Method Architecture and Key Experimental Result",
      "left_column": {
        "heading": "Key Design",
        "bullets": [
          {"text": "Mechanism A improves stability by 2.4x (Fig. 2)", "level": 0}
        ]
      },
      "right_column": {
        "heading": "Performance Curve",
        "figures": [
          {
            "fig_id": "Fig. 2",
            "path": "/app/work/materials/extracted_assets/pdf_p04_img01.png",
            "caption": "Fig. 2: Performance comparison across baselines (Source: Paper p.4)."
          }
        ]
      },
      "notes": "Walk audience through axes, legend, and main trend in Fig. 2.",
      "source_refs": ["paper:p04_fig2", "paper:p04_b011"]
    },
    {
      "slide_id": "S04",
      "layout_role": "title_content",
      "narrative_role": "benchmark",
      "duration_seconds": 80,
      "title": "Quantitative Benchmark Comparison",
      "bullets": [
        {"bold_prefix": "Primary Gain:", "text": "Proposed method improves Metric A by +7.8 pt while cutting latency by 25% (Table 1).", "level": 0}
      ],
      "table": {
        "headers": ["Method", "Metric A (%)", "Metric B (ms)"],
        "rows": [
          ["Baseline", "78.4", "42.1"],
          ["Proposed", "86.2", "31.5"]
        ],
        "caption": "Table 1: Main benchmark results (Paper p.6, Table 1)."
      },
      "notes": "Highlight the +7.8 pt gain and lower latency.",
      "source_refs": ["paper:p06_table1"]
    }
  ],
  "uncertainty": []
}
```

### Supported Slide Content Keys
- `layout_role`: `"cover"` | `"section"` | `"title_content"` | `"two_column"` | `"picture_caption"` | `"title_only"` | `"blank"`.
- `layout_idx`: Optional explicit 0-based index from `template_profile.json` (takes priority over `layout_role`).
- `narrative_role`: Academic story role (`"cover"`, `"problem"`, `"method"`, `"results"`, `"benchmark"`, `"limitations"`, `"conclusion"`).
- `duration_seconds`: Optional estimated talk pacing in seconds.
- `bullets`: List of strings or `{"text": str, "level": 0|1|2, "bold_prefix": str}`.
- `left_column` / `right_column`: Prefer putting two-column content strictly inside `left_column` and `right_column` rather than mixing with top-level `bullets`/`figures`/`table`. Each column supports any combination of `heading`, `bullets`, `figures`, and `table`; if top-level content is accidentally mixed with a column, `build_deck.py` routes/merges it into the columns and logs `mixed_top_level_routed` / `mixed_top_level_merged` so nothing is silently lost.
- `figures`: List of `{"fig_id": str, "path": str, "caption": str, "pdf_page": int (optional 1-based page for PDF figures), "crop_bbox": [x0, y0, x1, y1] (optional PDF crop rectangle in PDF points, PDF figures only; ignored with a change record on raster images)}`. Multiple figures auto-select the highest-area non-overlapping grid with `0%` aspect distortion, and same-page PDF crops receive unique hashed filenames.
- `table`: `{"headers": [...], "rows": [[...]], "caption": str}` with content-weighted column widths, actual-height caption clearance, and light/dark WCAG contrast styling.
- `callout`: Optional concise highlighted takeaway strip above the footer (≥ 11.0pt).
- `notes`: Speaker notes written directly into `slide.notes_slide`.
- `source_refs` / `source_quotes`: Verifiable provenance IDs (`paper:pXX_bYYY`, `deck:sXX`, `fig:filename`) and verbatim source excerpts.

---

## 2. `/app/output/result.json` (Final Structured Deliverable)

`emit_result.py` inspects `/input/case.json`'s `output_contract`, maps standard semantic aliases (plus any custom fields passed via `--extra-json` or `--contract-map`), warns explicitly on any unmapped contract keys (never fabricating silent `[]` stubs), reads `--audit /app/work/audit_report.json` for real `master_inheritance_verified` and `compliance_checks`, and emits companion Markdown logs (`evidence_map.md`, `change_log.md`):

```json
{
  "case_id": "<exact case_id from /input/case.json>",
  "status": "completed",
  "deliverables": {
    "pptx_path": "/app/output/presentation.pptx",
    "pdf_path": "/app/output/presentation.pdf",
    "preview_pngs": ["/app/output/previews/slide_01.png"],
    "evidence_map_md": "/app/output/evidence_map.md",
    "change_log_md": "/app/output/change_log.md"
  },
  "template_adaptation_summary": {
    "template_file": "<template filename>",
    "theme_name": "<theme name>",
    "slide_dimensions_in": [13.333, 7.5],
    "total_slides": 10,
    "layouts_used": {"Title Slide": 1, "Title and Content": 6, "Two Content": 3},
    "master_inheritance_verified": true,
    "fonts_declared": ["Carlito", "Noto Sans CJK SC"],
    "pdf_font_substitutions": []
  },
  "slide_evidence_map": [
    {
      "slide_number": 1,
      "slide_id": "S01",
      "layout_used": "Title Slide",
      "narrative_role": "cover",
      "claim": "Main title and talk context",
      "duration_seconds": 30,
      "figure_refs": [],
      "table_refs": [],
      "source_refs": ["paper:p01_b001"],
      "notes_present": true
    }
  ],
  "sources": [
    {
      "claim_or_slide": "S03",
      "source_file": "paper.pdf",
      "location": "p04_b011 / Fig. 2",
      "quote": "Short verbatim excerpt or figure label from source"
    }
  ],
  "uncertainty": [],
  "change_records": []
}
```

### Honesty Rules
- `status`: `"completed"` only when editable `.pptx`, real PDF/PNG rendering (`page_count_match == true`), zero missing figures, and zero audit errors all hold; `"partial"` when rendering was unavailable/incomplete or a source figure was missing; `"failed"` if `.pptx` was not produced.
- `master_inheritance_verified`: `true`/`false` strictly from `--audit /app/work/audit_report.json` (`null` if `audit_output.py` was not supplied).
- Never fabricate metrics, figure numbers, citations, or nonexistent PDF/PNG paths.
