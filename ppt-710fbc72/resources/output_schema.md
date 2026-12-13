# Input/Output Contracts (`deck_spec.json` & `result.json`)

This reference documents the lightweight authoring schema for `build_deck.py` and the honest provenance contract for `/app/output/result.json`.

---

## 1. `deck_spec.json` (Input to `build_deck.py`)

Keep `deck_spec.json` concise, factual, and grounded in IDs from `source_paper.md` / `source_deck.json`.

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
      "title": "Main Paper or Talk Title",
      "subtitle": "Authors, Affiliation, Venue / Date",
      "bullets": [],
      "notes": "Opening script covering motivation and talk roadmap.",
      "source_refs": ["paper:p01_b001", "paper:p01_b002"]
    },
    {
      "slide_id": "S02",
      "layout_role": "title_content",
      "title": "Takeaway-First Slide Claim",
      "bullets": [
        {"text": "Concise claim grounded in source data (<= 18 words or ~35 CJK chars)", "level": 0, "bold_prefix": "Problem:"},
        {"text": "Supporting quantitative evidence with exact units", "level": 1}
      ],
      "callout": "Bottom takeaway line (optional)",
      "notes": "Detailed verbal explanation, transition, and timing cue.",
      "source_refs": ["paper:p02_b004", "deck:s02"]
    },
    {
      "slide_id": "S03",
      "layout_role": "two_column",
      "title": "Method Architecture and Key Experimental Result",
      "left_column": {
        "heading": "Key Design",
        "bullets": [
          {"text": "Mechanism A improves stability by 2.4x", "level": 0}
        ]
      },
      "right_column": {
        "figures": [
          {
            "fig_id": "Fig. 2",
            "path": "/app/work/extracted_assets/pdf_p04_img01.png",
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
      "title": "Quantitative Benchmark Comparison",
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
  ]
}
```

### Supported Slide Content Keys
- `layout_role`: `"cover"` | `"section"` | `"title_content"` | `"two_column"` | `"picture_caption"` | `"title_only"` | `"blank"`.
- `layout_idx`: Optional explicit 0-based index from `template_profile.json` (takes priority over `layout_role`).
- `bullets`: List of strings or `{"text": str, "level": 0|1|2, "bold_prefix": str}`.
- `left_column` / `right_column`: Each accepts any of `heading`, `bullets`, `figures`, `table`.
- `figures`: List of `{"fig_id": str, "path": str, "caption": str, "pdf_page": int (optional 1-based page if cropping/rendering PDF figure)}`. Multiple figures auto-arrange into a clean non-overlapping grid with aspect-ratio lock.
- `table`: `{"headers": [...], "rows": [[...]], "caption": str}`.
- `callout`: Optional concise highlighted takeaway strip at bottom of content area.
- `notes`: Speaker notes written directly into `slide.notes_slide`.
- `source_refs`: List of verifiable IDs (`paper:pXX_bYYY`, `deck:sXX`, `fig:filename`).

---

## 2. `/app/output/result.json` (Final Structured Deliverable)

Always inspect `/input/case.json`'s `output_contract` first and include **every** required top-level field verbatim, plus the mandatory provenance envelope:

```json
{
  "case_id": "<exact case_id from /input/case.json>",
  "status": "completed",
  "deliverables": {
    "pptx_path": "/app/output/presentation.pptx",
    "pdf_path": "/app/output/presentation.pdf",
    "preview_pngs": ["/app/output/previews/slide_01.png"],
    "audit_report_path": "/app/work/audit_report.json"
  },
  "template_adaptation_summary": {
    "template_file": "<template filename>",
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
      "claim": "Main title and talk context",
      "figure_refs": [],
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
  "uncertainty": [
    {
      "target": "slide_05_figure_resolution",
      "reason": "low_resolution_source_figure",
      "details": "Source bitmap is 420x260px; scaled conservatively without upscaling distortion.",
      "mitigation": "Preserved exact aspect ratio and noted original resolution."
    }
  ],
  "change_records": [
    {
      "slide_number": 3,
      "category": "placeholder_fallback",
      "action": "Template lacked dedicated PICTURE placeholder; placed aspect-locked figure inside right safe content zone."
    }
  ]
}
```

### Honesty Rules
- `status`: `"completed"` only when editable `.pptx`, rendered verification (or honest environment limit), and `result.json` are all produced; use `"partial"` if an input file is corrupt/missing or rendering failed, and record the exact blocker in `uncertainty`.
- Never fabricate metrics, figure numbers, citations, or font/render success states.
