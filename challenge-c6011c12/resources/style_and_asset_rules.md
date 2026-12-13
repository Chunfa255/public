# Style Unification, Asset Reuse & Dual-Mode Rules

## 1. Scientific Content & Structural Invariants (Non-Negotiable)
When unifying a figure series, **never alter the scientific meaning**:
1. **Node & Stage Count Parity**: Each unified figure must preserve the exact number of logical nodes/stages as its input (background canvas `<rect>` does not count as a node).
2. **Layout Orientation Parity**: Preserve horizontal (`left -> right`), vertical (`top -> bottom`), or grid arrangements; do not transpose or reorder stages.
3. **Data, Units & Labels**: Preserve all numerical parameters, units (e.g., `37 °C`, `5% CO2`, `450 nm`), chemical/biological identifiers, and arrow directions.
4. **Canonical Terminology (`terms.csv`)**: Only modify label wording when an explicit mapping is given in `terms.csv` (or `case.json`/`task.md`). Keep all other scientific wording intact.

## 2. Visual Consistency Rules (Vector SVG Pipeline)
Apply one canonical rule set derived from `style.json` across the entire series:
- **Color Palette**: Use a single deterministic cross-series mapping (`series_color_map` + optional `stage_colors` overrides). Keep semantic differentiation between distinct node roles rather than flattening every box to one color.
- **Typography**: Enforce one unified `font-family` on both root `<svg>` and every `<text>`/`<tspan>` element, removing conflicting inline `style="font-family:..."` overrides. Preserve clear 3-tier sizing (`title_font_size > label_font_size > caption_font_size`) and automatic WCAG dark/light text contrast.
- **Geometry & Connectors**: Standardize node `stroke`, `stroke-width`, `rx`/`ry` corner radius, and arrow `<marker id="unified-arrow">` across all figures.
- **Reusable Assets (`assets_map.json` + external `*.svg`)**:
  - Register each asset inside `<defs><symbol id="asset-<id>" viewBox="...">` with unified stroke/fill colors.
  - Instantiate assets via `<g class="unified-asset" data-asset-id="..."><use href="#asset-..." xlink:href="#asset-..." .../></g>`.
  - Place icons with padding (left for wide boxes, top-center for tall boxes) and nudge overlapping text safely within the box so labels never collide with icons or clip outside the node.

## 3. Adding or Replacing a Figure (Rule Reuse)
When a case asks to add a new figure (e.g., `series_c.svg` / `series_d.svg`) or replace an existing one:
1. Reuse the confirmed `/app/output/style_config.json` and `/app/output/asset_mapping.json` directly—do not re-invent colors, fonts, or icon styles.
2. Either unify an existing draft SVG with `unify_series.py unify` or build a new structured SVG from JSON spec via `unify_series.py add-figure`.
3. Render its PNG preview and include it in `audit_series.py` alongside the rest of the series to confirm zero drift.

## 4. Dual-Mode Protocol: When `environment/resources.yaml` Provides an Image-Generation Model
If `inspect_case.py` detects an image-generation endpoint/tool in `environment/resources.yaml` AND the case explicitly requires generating/editing raster scientific illustrations (`.png`/`.jpg`) rather than editable SVGs:
1. **Lock Style Tokens First**: Extract exact hex palette, line-art vs flat-vector rendering style, background color, font style, and aspect ratio into `style_config.json`.
2. **Lock Asset Sheet / Object Inventory**: Record exact object count, object identities, reference asset paths, and stage-to-object bindings in `asset_mapping.json`.
3. **Structured Prompt Template (Reuse Across Every Figure in the Series)**:
   - `[Style Block]` (identical verbatim across all figures): flat scientific vector illustration, exact palette hex codes, uniform line weight, clean white/specified background, consistent sans-serif labels, no decorative clutter.
   - `[Asset Reference Block]`: bind each specified object to its reference asset image/description and exact count.
   - `[Figure-Specific Content Block]`: exact layout orientation, stage sequence, arrows, and verbatim scientific labels from the case input.
   - `[Negative Constraints]`: do not add extra objects, do not change node count or flow direction, do not alter numbers/units, no watermarks or inconsistent shading.
4. **Verify Actual Generated Files**: Always inspect the generated images (dimensions, non-blank check, object count, label legibility) and record the exact model/tool used and any observed visual limitations honestly in `result.json`.
