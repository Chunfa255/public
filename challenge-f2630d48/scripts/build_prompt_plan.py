#!/usr/bin/env python3
"""Build a deterministic edit checklist, wrapping hints, prompt draft, and labels_check template.

Reads /app/work/case_brief.json produced by inspect_case.py and generates:
1. /app/work/prompt_draft.md   - structured image-editing prompt template with exact terms & rules
2. /app/work/labels_check_template.json - pre-seeded label audit skeleton
3. Compact JSON summary on stdout.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import re
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from unicode_typography import CONFUSABLE_SPEC, SCIENTIFIC_SPECIAL_CHARS, analyze_unicode_risks


CJK_RE = re.compile(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
PROTECTED_SPAN_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:μm|um|nm|mm|cm|mL|μL|uL|mg/mL|kg|g|°C|K|%|h|min|s|Hz|kHz|MHz|mV|V|mA|A|Pa|kPa|MPa|mol/L|M|mM|μM|nM)\b)"
    r"|(?:[pP]\s*[<>=≤≥]\s*\d+(?:\.\d+)?)"
    r"|(?:[A-Z][A-Za-z0-9]*(?:[-–][A-Za-z0-9α-ωΑ-Ω]+)+)"
)


def visual_width(text: str) -> float:
    """Estimate normalized horizontal width (Latin ~1.0, CJK ~1.85)."""
    w = 0.0
    for ch in text:
        if CJK_RE.match(ch):
            w += 1.85
        elif ch.isupper():
            w += 1.15
        elif ch.isspace():
            w += 0.5
        else:
            w += 1.0
    return round(w, 2)


def suggest_balanced_wrap(text: str, target_lines: int = 2) -> list[str]:
    """Suggest semantic balanced line breaks without splitting protected scientific tokens."""
    clean = " ".join(text.strip().split())
    if not clean or target_lines <= 1:
        return [clean] if clean else []

    # Protect number+unit, p-values, hyphenated acronyms using non-breaking placeholder
    placeholders: dict[str, str] = {}

    def _mask(match: re.Match[str]) -> str:
        key = f"__TOK{len(placeholders)}__"
        placeholders[key] = match.group(0)
        return key

    masked = PROTECTED_SPAN_RE.sub(_mask, clean)

    # Decide tokenization: whitespace-separated if mostly Latin, else CJK-aware chunks
    if " " in masked and len(CJK_RE.findall(masked)) < len(masked) * 0.4:
        tokens = masked.split(" ")
        sep = " "
    else:
        # Split on punctuation / spaces / CJK boundaries while keeping __TOK...__ intact
        tokens = re.findall(r"__TOK\d+__|[A-Za-z0-9._/%+-]+|[\u4e00-\u9fff]|[，、；：（）()—\-–/]", masked)
        sep = ""

    if len(tokens) <= 1:
        return [clean]

    # Restore tokens for accurate width calculation
    real_tokens = [placeholders.get(t, t) for t in tokens]
    total_w = sum(visual_width(t) for t in real_tokens)
    target_w = total_w / target_lines

    lines: list[list[str]] = [[]]
    cur_w = 0.0
    for idx, tok in enumerate(real_tokens):
        tw = visual_width(tok)
        remaining_tokens = len(real_tokens) - idx
        remaining_lines = target_lines - len(lines)
        if (
            lines[-1]
            and remaining_lines > 0
            and cur_w + tw * 0.5 > target_w
            and remaining_tokens >= remaining_lines
            and tok not in ("，", "、", "；", "：", ")", "）", ".", ",")
        ):
            lines.append([tok])
            cur_w = tw
        else:
            lines[-1].append(tok)
            cur_w += tw

    joined = [sep.join(parts).strip() for parts in lines if parts]
    return joined


def format_terms_table(terms: list[dict[str, str]]) -> tuple[str, list[dict[str, Any]]]:
    lines: list[str] = []
    analyzed: list[dict[str, Any]] = []
    for t in terms:
        src = t.get("source", "")
        tgt = t.get("target", "")
        note = t.get("note", "")
        sw = visual_width(src)
        tw = visual_width(tgt)
        ratio = round(tw / sw, 2) if sw > 0 else 1.0
        wrap_hint: list[str] = []
        if tw > 18 or (sw > 0 and ratio > 1.35 and tw > 12):
            wrap_hint = suggest_balanced_wrap(tgt, target_lines=2)
        analyzed.append(
            {
                "id": t.get("id", ""),
                "source": src,
                "target": tgt,
                "note": note,
                "width_ratio_target_over_source": ratio,
                "suggested_wrap": wrap_hint,
            }
        )
        wrap_note = f" | wrap hint: `{' / '.join(wrap_hint)}`" if wrap_hint else ""
        extra_note = f" ({note})" if note else ""
        lines.append(f"- [{t.get('id', '')}] `{src}` -> `{tgt}`{extra_note}{wrap_note}")
    return "\n".join(lines), analyzed


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate structured prompt draft and labels_check template from case_brief.json.")
    parser.add_argument("--brief", default="/app/work/case_brief.json", help="Path to case_brief.json")
    parser.add_argument("--rules", default="", help="Optional path to editing_rules.json")
    parser.add_argument("--out-prompt", default="/app/work/prompt_draft.md", help="Output path for prompt draft markdown")
    parser.add_argument("--out-labels-tpl", default="/app/work/labels_check_template.json", help="Output path for labels_check template JSON")
    args = parser.parse_args()

    brief_path = Path(args.brief)
    if not brief_path.exists():
        print(json.dumps({"error": f"brief not found: {brief_path}"}, ensure_ascii=False))
        return 1

    brief = json.loads(brief_path.read_text(encoding="utf-8", errors="replace"))
    rules: dict[str, Any] = {}
    if args.rules and Path(args.rules).exists():
        rules = json.loads(Path(args.rules).read_text(encoding="utf-8", errors="replace"))

    case_id = brief.get("case_id") or "UNKNOWN_CASE"
    title = brief.get("title") or ""
    source_kind = brief.get("source_kind") or "raster"
    rec_strategy = brief.get("recommended_strategy") or "hybrid_solid_box_or_model_with_pixel_lock"
    img = (brief.get("original_images") or [{}])[0]
    svg_info = (brief.get("original_svgs") or [{}])[0]
    w = img.get("width") or svg_info.get("width_attr")
    h = img.get("height") or svg_info.get("height_attr")
    ratio = img.get("aspect_ratio")
    hints = brief.get("scenario_hints") or {}
    modes = hints.get("detected_modes") or ["surgical_typo_or_acronym_fix"]
    lang_hint = hints.get("target_language_hint") or "confirm_from_task_md"
    terms = brief.get("terms_normalized") or []
    font_rules = brief.get("font_rules")
    cap_scope = brief.get("capability_scope")
    unicode_risks = brief.get("unicode_risks") or analyze_unicode_risks(terms)
    font_probe = brief.get("font_glyph_probe") or {}

    terms_md, terms_analyzed = format_terms_table(terms)

    # Pull scenario directives from rules if loaded
    directives: list[str] = []
    playbooks = rules.get("scenario_playbooks") or {}
    for m in modes:
        pb = playbooks.get(m) or {}
        for d in pb.get("prompt_directives") or []:
            if d not in directives:
                directives.append(d)

    # Build structured prompt draft for the Agent to refine with exact task.md details
    prompt_sections = [
        f"# Structured Image-Editing Prompt Plan (`{case_id}`)",
        "",
        f"- **Case Title**: {title}",
        f"- **Source Kind & Recommended Route**: `{source_kind}` -> `{rec_strategy}`",
        f"- **Original Geometry**: `{w} x {h}` (aspect ratio `{ratio}`, `{img.get('orientation', 'svg' if source_kind == 'svg' else 'unknown')}`)",
        f"- **Detected Scenario Modes**: `{', '.join(modes)}`",
        f"- **Target Language Hint**: `{lang_hint}` *(Confirm exact requirement from `/input/task.md` and `/input/capability_scope.json` before editing!)*",
        "",
        "## 1. Execution Route & Non-Target Preservation",
        "- **Route A (Static SVG)**: Run `deterministic_edit.py svg` for zero-hallucination XML/tspan editing and pixel-exact non-target preservation.",
        "- **Route B (PNG Solid-Color Boxes)**: Run `deterministic_edit.py probe-boxes` + inspect `original.png`; for verified solid-color boxes (`confirmed_text_only: true`), `deterministic_edit.py png-boxes` renders exact system fonts with 0% spelling error and 0 outside pixel drift.",
        "- **Route C (Complex/Textured PNG via Image-Editing Model)**: Call the model in `environment/resources.yaml` (prefer local/masked edit or background-only text removal + deterministic overlay), then run `visual_qc.py --plan ...` and `deterministic_edit.py lock-outside` (when aligned) to lock non-target pixels.",
        f"- Keep the exact canvas composition, aspect ratio (`{w}x{h}`), background color, color palette, shapes, icons, arrows, connectors, and visual hierarchy of the reference image.",
        "- Strict language lock: render ONLY the required target language version (`en` / `zh` / `bilingual` per `task.md` & `capability_scope.json`). Do NOT translate untouched English labels into Chinese unless explicitly required.",
        "- Scientific fidelity: preserve every scientific qualifier, unit, Greek letter, subscript, superscript, and operator verbatim.",
        "",
        "## 2. Scenario-Specific Prompt Directives",
    ]
    if directives:
        prompt_sections.extend(f"- {d}" for d in directives)
    else:
        prompt_sections.append("- Apply minimal surgical edits strictly to the listed target labels while preserving everything else.")

    prompt_sections.extend(
        [
            "",
            "## 3. Font & Capability Rules Snapshot",
            "### `font_rules.json`",
            "```json",
            json.dumps(font_rules, ensure_ascii=False, indent=2) if font_rules is not None else "null",
            "```",
            "### `capability_scope.json`",
            "```json",
            json.dumps(cap_scope, ensure_ascii=False, indent=2) if cap_scope is not None else "null",
            "```",
        ]
    )

    # Unicode & Homoglyph Guard Section
    special_chars = unicode_risks.get("unique_special_chars") or []
    mixed_warns = unicode_risks.get("mixed_variant_warnings") or []
    prompt_sections.extend(["", "## 3.5 Unicode Homoglyph & Font-Glyph Guard (Exact Codepoints)"])
    if special_chars:
        for sc in special_chars[:25]:
            prompt_sections.append(f"- `{sc['char']}` (`{sc['codepoint']}`, {sc['unicode_name']}): {sc['hint']}")
    else:
        prompt_sections.append("- No special non-ASCII scientific symbols detected in structured entries; still check `task.md` for μ/µ, −/-, °, subscripts/superscripts.")
    for mw in mixed_warns:
        prompt_sections.append(f"- **WARNING**: {mw}")
    for fc in (font_probe.get("checks") or []):
        if not fc.get("resolved"):
            prompt_sections.append(f"- **Font check**: `{fc.get('requested_family')}` -> {fc.get('error')}")
        elif fc.get("missing_glyphs"):
            miss_desc = ", ".join(f"{m['char']}({m['codepoint']})" for m in fc["missing_glyphs"])
            prompt_sections.append(f"- **MISSING GLYPH WARNING** in `{fc.get('requested_family')}`: {miss_desc}")
        else:
            prompt_sections.append(f"- **Font verified**: `{fc.get('requested_family')}` (`{fc.get('meta', {}).get('resolution_method')}`, cmap_verified=`{fc.get('meta', {}).get('cmap_verified')}`)")

    if terms_md:
        prompt_sections.extend(
            [
                "",
                f"## 4. Verbatim Terminology Table from `terms.json` ({len(terms)} entries — copy ALL into image edit prompt)",
                terms_md,
            ]
        )
    else:
        prompt_sections.extend(
            [
                "",
                "## 4. Exact Target Edits (Fill from `/input/task.md` before invoking image model)",
                "- For each edit in `task.md`, list: `[Location] BEFORE -> AFTER` + character-by-character spelling for acronyms/formulas + line-break plan if long.",
            ]
        )

    prompt_sections.extend(
        [
            "",
            "## 5. Prompt Assembly Template for Image-Generation / Image-Editing Model",
            "```text",
            "Edit the provided scientific figure strictly according to the exact text instructions below.",
            f"Keep the exact layout, aspect ratio ({w}x{h}), colors, arrows, shapes, borders, and all non-target text completely unchanged.",
            "Target language policy: <INSERT EXACT TARGET LANGUAGE FROM task.md / capability_scope.json>.",
            "Typography rules: <INSERT EXACT FONT FAMILY / SIZE / ALIGNMENT RULES FROM font_rules.json>.",
            "Exact text edits (apply ALL, do not skip or invent any wording):",
            "1. <Location>: Change '<BEFORE>' to '<AFTER>' (exact spelling/symbols: ...).",
            "...",
            "Ensure crisp, legible, anti-aliased text with zero spelling errors, zero garbled characters, zero overlapping/clipped labels, and clean background restoration where text is deleted.",
            "```",
        ]
    )

    out_prompt = Path(args.out_prompt)
    out_prompt.parent.mkdir(parents=True, exist_ok=True)
    out_prompt.write_text("\n".join(prompt_sections) + "\n", encoding="utf-8")

    # Seed labels_check_template.json
    seeded_items: list[dict[str, Any]] = []
    for t in terms_analyzed:
        tgt_str = t["target"]
        special_cps = [
            f"{ch}:{f'U+{ord(ch):04X}'}"
            for ch in tgt_str
            if ch in CONFUSABLE_SPEC or ch in SCIENTIFIC_SPECIAL_CHARS
        ]
        seeded_items.append(
            {
                "label_id": t["id"],
                "operation": "bilingual" if lang_hint == "bilingual" else "translate",
                "location": t["note"] or "verify_from_figure",
                "source_text": t["source"],
                "expected_text": tgt_str,
                "expected_special_codepoints": list(dict.fromkeys(special_cps)),
                "observed_text": "",
                "language_expected": lang_hint,
                "language_match": None,
                "spelling_and_symbols_match": None,
                "layout_legible": None,
                "non_target_untouched": None,
                "status": "unverified",
                "verification_method": "",
                "notes": "",
            }
        )

    labels_tpl = {
        "case_id": case_id,
        "target_language": lang_hint,
        "language_policy_verified": False,
        "font_rules_applied": [],
        "summary": {
            "total_checked": len(seeded_items),
            "passed": 0,
            "needs_attention": len(seeded_items),
            "non_target_preserved": None,
        },
        "items": seeded_items,
        "preserved_elements_check": [
            {
                "element": "Non-target labels, arrows, icons, colors, and overall topology",
                "status": "unverified",
                "notes": "Verify after visual_qc.py comparison and crop inspection.",
            }
        ],
        "uncertainty": [],
    }

    out_tpl = Path(args.out_labels_tpl)
    out_tpl.parent.mkdir(parents=True, exist_ok=True)
    out_tpl.write_text(json.dumps(labels_tpl, ensure_ascii=False, indent=2), encoding="utf-8")

    summary = {
        "case_id": case_id,
        "source_kind": source_kind,
        "recommended_strategy": rec_strategy,
        "prompt_draft": str(out_prompt),
        "labels_check_template": str(out_tpl),
        "detected_modes": modes,
        "target_language_hint": lang_hint,
        "terms_seeded": len(seeded_items),
        "long_terms_needing_wrap": [t["id"] for t in terms_analyzed if t["suggested_wrap"]],
        "unicode_special_char_count": len(special_chars),
        "unicode_mixed_variant_warnings": mixed_warns,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
