#!/usr/bin/env python3
"""Step 1: Inspect runtime case inputs, slide workorder, master template layouts,
starting deck structure, pre-edit baseline snapshot, and sandbox tools/fonts.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from common import (
    atomic_write_json,
    atomic_write_text,
    compact_text,
    emu_to_in,
    ensure_dir,
    probe_environment,
    read_json,
    read_text_safe,
    sha256_file,
)

DRAWING_NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}


def first_present(mapping: dict[str, Any], keys: list[str], default: Any = None) -> Any:
    for k in keys:
        if k in mapping and mapping[k] not in (None, ""):
            return mapping[k]
    return default


def deep_find_keys(obj: Any, target_keys: set[str], out: dict[str, Any]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = k.lower()
            if kl in target_keys and kl not in out and v not in (None, ""):
                out[kl] = v
            deep_find_keys(v, target_keys, out)
    elif isinstance(obj, list):
        for item in obj:
            deep_find_keys(item, target_keys, out)


def extract_theme_info(prs: Any) -> dict[str, Any]:
    """Read theme fonts and accent/dark/light colors from the primary slide master."""
    info: dict[str, Any] = {"major_font": None, "minor_font": None, "colors": {}}
    try:
        master = prs.slide_masters[0]
        theme_part = None
        for rel in master.part.rels.values():
            if "theme" in rel.reltype:
                theme_part = rel.target_part
                break
        if theme_part is None:
            return info
        root = ET.fromstring(theme_part.blob)
        major = root.find(".//a:fontScheme/a:majorFont/a:latin", DRAWING_NS)
        minor = root.find(".//a:fontScheme/a:minorFont/a:latin", DRAWING_NS)
        major_ea = root.find(".//a:fontScheme/a:majorFont/a:ea", DRAWING_NS)
        minor_ea = root.find(".//a:fontScheme/a:minorFont/a:ea", DRAWING_NS)
        if major is not None and major.attrib.get("typeface"):
            info["major_font"] = major.attrib["typeface"]
        if minor is not None and minor.attrib.get("typeface"):
            info["minor_font"] = minor.attrib["typeface"]
        if major_ea is not None and major_ea.attrib.get("typeface"):
            info["major_ea_font"] = major_ea.attrib["typeface"]
        if minor_ea is not None and minor_ea.attrib.get("typeface"):
            info["minor_ea_font"] = minor_ea.attrib["typeface"]

        clr_scheme = root.find(".//a:clrScheme", DRAWING_NS)
        if clr_scheme is not None:
            for child in clr_scheme:
                tag = child.tag.split("}")[-1]
                srgb = child.find("a:srgbClr", DRAWING_NS)
                sys_clr = child.find("a:sysClr", DRAWING_NS)
                if srgb is not None and srgb.attrib.get("val"):
                    info["colors"][tag] = "#" + srgb.attrib["val"]
                elif sys_clr is not None and sys_clr.attrib.get("lastClr"):
                    info["colors"][tag] = "#" + sys_clr.attrib["lastClr"]
    except Exception as exc:
        info["theme_parse_warning"] = str(exc)
    return info


def inspect_pptx_structure(pptx_path: Path, include_slides: bool = True) -> dict[str, Any]:
    from pptx import Presentation

    prs = Presentation(str(pptx_path))
    slide_w = emu_to_in(prs.slide_width)
    slide_h = emu_to_in(prs.slide_height)

    layouts: list[dict[str, Any]] = []
    for idx, layout in enumerate(prs.slide_layouts):
        phs: list[dict[str, Any]] = []
        for ph in layout.placeholders:
            try:
                ph_type = str(ph.placeholder_format.type).split("(")[0].strip()
                ph_idx = int(ph.placeholder_format.idx)
            except Exception:
                ph_type = "UNKNOWN"
                ph_idx = -1
            phs.append(
                {
                    "idx": ph_idx,
                    "type": ph_type,
                    "name": ph.name,
                    "box_in": [
                        emu_to_in(ph.left),
                        emu_to_in(ph.top),
                        emu_to_in(ph.width),
                        emu_to_in(ph.height),
                    ],
                }
            )
        layouts.append(
            {
                "layout_index": idx,
                "name": layout.name,
                "placeholder_count": len(phs),
                "placeholders": phs,
            }
        )

    slides_summary: list[dict[str, Any]] = []
    used_fonts: set[str] = set()
    if include_slides:
        for s_idx, slide in enumerate(prs.slides, start=1):
            shapes_info: list[dict[str, Any]] = []
            title_text = ""
            for sh in slide.shapes:
                sh_info: dict[str, Any] = {
                    "shape_id": sh.shape_id,
                    "name": sh.name,
                    "shape_type": str(sh.shape_type).split("(")[0].strip(),
                    "is_placeholder": bool(sh.is_placeholder),
                    "box_in": [
                        emu_to_in(sh.left),
                        emu_to_in(sh.top),
                        emu_to_in(sh.width),
                        emu_to_in(sh.height),
                    ],
                }
                if sh.is_placeholder:
                    try:
                        sh_info["placeholder_idx"] = int(sh.placeholder_format.idx)
                        sh_info["placeholder_type"] = str(sh.placeholder_format.type).split("(")[0].strip()
                    except Exception:
                        pass
                if sh.has_text_frame:
                    txt = sh.text_frame.text.strip()
                    sh_info["text_preview"] = compact_text(txt, 220)
                    sh_info["paragraph_count"] = len(sh.text_frame.paragraphs)
                    if not title_text and (
                        sh == slide.shapes.title
                        or (sh.is_placeholder and sh_info.get("placeholder_idx") == 0)
                    ):
                        title_text = compact_text(txt, 140)
                    for para in sh.text_frame.paragraphs:
                        if para.font and para.font.name:
                            used_fonts.add(para.font.name)
                        for run in para.runs:
                            if run.font and run.font.name:
                                used_fonts.add(run.font.name)
                if sh.has_table:
                    tbl = sh.table
                    sh_info["table_dims"] = [len(tbl.rows), len(tbl.columns)]
                if sh.shape_type == 13:  # PICTURE
                    try:
                        img = sh.image
                        sh_info["image_size_px"] = list(img.size)
                        sh_info["image_ext"] = img.ext
                    except Exception:
                        pass
                shapes_info.append(sh_info)

            notes_text = ""
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes_text = slide.notes_slide.notes_text_frame.text.strip()

            slides_summary.append(
                {
                    "slide_number": s_idx,
                    "layout_name": slide.slide_layout.name,
                    "title": title_text,
                    "shape_count": len(shapes_info),
                    "shapes": shapes_info,
                    "speaker_notes_preview": compact_text(notes_text, 220),
                    "has_speaker_notes": bool(notes_text),
                }
            )

    theme = extract_theme_info(prs)
    for key in ("major_font", "minor_font", "major_ea_font", "minor_ea_font"):
        if theme.get(key):
            used_fonts.add(theme[key])

    return {
        "path": pptx_path.as_posix(),
        "sha256": sha256_file(pptx_path),
        "slide_width_in": slide_w,
        "slide_height_in": slide_h,
        "aspect_ratio": round(slide_w / slide_h, 3) if slide_h else None,
        "slide_count": len(prs.slides),
        "master_count": len(prs.slide_masters),
        "theme": theme,
        "used_fonts": sorted(used_fonts),
        "layouts": layouts,
        "slides": slides_summary,
    }


def resolve_candidate_path(raw: Any, input_dir: Path) -> Path | None:
    if not raw or not isinstance(raw, str):
        return None
    p = Path(raw)
    if p.exists():
        return p.resolve()
    for base in (input_dir, input_dir / "artifacts"):
        cand = (base / raw).resolve()
        if cand.exists():
            return cand
    return None


def discover_inputs(input_dir: Path) -> dict[str, list[str]]:
    buckets: dict[str, list[str]] = {
        "pptx": [],
        "pdf": [],
        "images": [],
        "data": [],
        "docs": [],
        "other": [],
    }
    if not input_dir.exists():
        return buckets
    img_exts = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".svg"}
    data_exts = {".json", ".csv", ".tsv", ".yaml", ".yml"}
    doc_exts = {".md", ".txt", ".rst"}
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        rel = p.relative_to(input_dir).as_posix()
        if ext == ".pptx":
            buckets["pptx"].append(rel)
        elif ext == ".pdf":
            buckets["pdf"].append(rel)
        elif ext in img_exts:
            buckets["images"].append(rel)
        elif ext in data_exts:
            buckets["data"].append(rel)
        elif ext in doc_exts:
            buckets["docs"].append(rel)
        else:
            buckets["other"].append(rel)
    return buckets


def infer_pptx_roles(
    input_dir: Path,
    pptx_rels: list[str],
    merged_meta: dict[str, Any],
) -> tuple[Path | None, Path | None]:
    template_path = resolve_candidate_path(
        first_present(
            merged_meta,
            [
                "template_path",
                "target_template",
                "target_template_path",
                "master_template",
                "template",
            ],
        ),
        input_dir,
    )
    starting_path = resolve_candidate_path(
        first_present(
            merged_meta,
            [
                "starting_deck",
                "starting_deck_path",
                "source_deck",
                "input_deck",
                "base_deck",
                "existing_deck",
            ],
        ),
        input_dir,
    )

    for rel in pptx_rels:
        full = (input_dir / rel).resolve()
        low = rel.lower()
        if template_path is None and any(k in low for k in ("template", "master", "theme")):
            template_path = full
        elif starting_path is None and any(
            k in low for k in ("starting", "draft", "source", "existing", "old", "orig", "deck")
        ):
            if full != template_path:
                starting_path = full

    # Fallback if only 1 pptx exists and neither matched keywords
    if template_path is None and starting_path is None and len(pptx_rels) == 1:
        template_path = (input_dir / pptx_rels[0]).resolve()
    return template_path, starting_path


def parse_slide_count_from_text(text: str) -> int | None:
    patterns = [
        r"(?:exact(?:ly)?|total|target)?\s*(\d{1,2})\s*(?:slides|页)",
        r"页数[：:\s]*(\d{1,2})",
    ]
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            val = int(m.group(1))
            if 1 <= val <= 60:
                return val
    return None


def render_brief_md(profile: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# Case Brief: `{profile.get('case_id')}`",
        "",
        f"- **Mode**: `{profile.get('mode')}`",
        f"- **Target slide count**: `{profile.get('constraints', {}).get('target_slide_count')}`",
        f"- **Audience**: `{profile.get('constraints', {}).get('audience')}`",
        f"- **Duration (min)**: `{profile.get('constraints', {}).get('duration_minutes')}`",
        f"- **Language**: `{profile.get('constraints', {}).get('language')}`",
        f"- **Output contract keys**: `{', '.join(profile.get('output_contract', []))}`",
        f"- **Target template**: `{profile.get('template_path')}`",
        f"- **Starting deck**: `{profile.get('starting_deck_path')}`",
        f"- **Baseline snapshot**: `{profile.get('baseline_snapshot_path')}`",
        "",
        "## Discovered Input Files",
    ]
    for bucket, files in profile.get("discovered_files", {}).items():
        if files:
            lines.append(f"- **{bucket}**: {', '.join(files)}")

    tmpl = profile.get("template_info")
    if tmpl:
        lines.extend(
            [
                "",
                f"## Template Layouts ({tmpl.get('slide_width_in')}in x {tmpl.get('slide_height_in')}in)",
                f"- Theme fonts: major=`{tmpl.get('theme', {}).get('major_font')}`, minor=`{tmpl.get('theme', {}).get('minor_font')}`",
            ]
        )
        for lay in tmpl.get("layouts", []):
            ph_desc = ", ".join(
                f"idx={p['idx']}({p['type']} {p['box_in']})" for p in lay.get("placeholders", [])
            )
            lines.append(f"- Layout `{lay['layout_index']}` (`{lay['name']}`): {ph_desc or 'no placeholders'}")

    start = profile.get("starting_deck_info")
    if start:
        lines.extend(["", f"## Starting Deck Slides ({start.get('slide_count')} slides)"])
        for sl in start.get("slides", []):
            lines.append(
                f"- Slide {sl['slide_number']} (`{sl['layout_name']}`): "
                f"title=\"{sl['title']}\" | shapes={sl['shape_count']} | notes={sl['has_speaker_notes']}"
            )

    font_warn = profile.get("font_warnings", [])
    if font_warn:
        lines.extend(["", "## Font Substitution Warnings"])
        for w in font_warn:
            lines.append(f"- {w}")

    tools = profile.get("environment", {}).get("cli_tools", {})
    lines.extend(
        [
            "",
            "## Runtime Environment",
            f"- Python packages: `{profile.get('environment', {}).get('python_packages')}`",
            f"- CLI tools: `soffice={bool(tools.get('soffice'))}`, `pdftoppm={bool(tools.get('pdftoppm'))}`, "
            f"`pdftotext={bool(tools.get('pdftotext'))}`, `fc-list={bool(tools.get('fc_list'))}`",
        ]
    )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect slide case inputs, template, starting deck, and tools.")
    parser.add_argument("--input-dir", default="/input", help="Input directory containing case.json, task.md, etc.")
    parser.add_argument("--work-dir", default="/app/work", help="Working directory for profile and snapshots.")
    parser.add_argument("--out", default=None, help="Output JSON path (default: <work-dir>/case_profile.json).")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    work_dir = ensure_dir(Path(args.work_dir))
    out_json = Path(args.out) if args.out else work_dir / "case_profile.json"
    out_md = out_json.parent / "case_brief.md"

    case_data: dict[str, Any] = {}
    workorder_data: dict[str, Any] = {}
    material_meta: dict[str, Any] = {}
    task_text = ""

    case_path = input_dir / "case.json"
    if case_path.exists():
        case_data = read_json(case_path)

    for wo_cand in (
        input_dir / "artifacts" / "slide-workorder.json",
        input_dir / "slide-workorder.json",
        input_dir / "workorder.json",
    ):
        if wo_cand.exists():
            workorder_data = read_json(wo_cand)
            break

    material_path = input_dir / "material.json"
    if material_path.exists():
        raw_mat = read_json(material_path)
        if isinstance(raw_mat, dict):
            material_meta = {k: v for k, v in raw_mat.items() if isinstance(v, (str, int, float, bool))}

    task_path = input_dir / "task.md"
    if task_path.exists():
        task_text = read_text_safe(task_path, max_chars=8000)

    discovered = discover_inputs(input_dir)

    merged_meta: dict[str, Any] = {}
    deep_find_keys(
        workorder_data,
        {
            "mode",
            "task_mode",
            "operation",
            "audience",
            "target_audience",
            "language",
            "target_language",
            "slide_count",
            "target_slide_count",
            "total_slides",
            "duration_minutes",
            "time_minutes",
            "time_limit_minutes",
            "template_path",
            "target_template",
            "target_template_path",
            "starting_deck",
            "starting_deck_path",
            "source_deck",
            "edit_instructions",
            "instructions",
        },
        merged_meta,
    )
    deep_find_keys(
        case_data,
        {
            "case_id",
            "mode",
            "audience",
            "language",
            "slide_count",
            "target_slide_count",
            "total_slides",
            "duration_minutes",
            "template_path",
            "target_template",
            "starting_deck",
            "starting_deck_path",
            "output_contract",
        },
        merged_meta,
    )

    template_path, starting_path = infer_pptx_roles(input_dir, discovered["pptx"], merged_meta)

    raw_mode = str(first_present(merged_meta, ["mode", "task_mode", "operation"], "")).lower()
    if "adapt" in raw_mode or "retemplate" in raw_mode or "migrate" in raw_mode:
        mode = "adapt"
    elif "edit" in raw_mode or "revise" in raw_mode or "update" in raw_mode:
        mode = "edit"
    elif "gen" in raw_mode or "create" in raw_mode or "build" in raw_mode:
        mode = "generate"
    else:
        if starting_path and template_path and starting_path != template_path:
            mode = "adapt"
        elif starting_path:
            mode = "edit"
        else:
            mode = "generate"

    target_slides = first_present(merged_meta, ["target_slide_count", "slide_count", "total_slides"])
    if isinstance(target_slides, str) and target_slides.isdigit():
        target_slides = int(target_slides)
    if target_slides is None and task_text:
        target_slides = parse_slide_count_from_text(task_text)

    default_contract = [
        "case_id",
        "status",
        "editable_source",
        "export_artifact",
        "content_map",
        "compliance_checks",
        "exceptions",
    ]
    raw_contract = case_data.get("output_contract")
    if isinstance(raw_contract, list) and all(isinstance(x, str) for x in raw_contract):
        output_contract = list(dict.fromkeys(default_contract + raw_contract))
    elif isinstance(raw_contract, dict):
        output_contract = list(dict.fromkeys(default_contract + list(raw_contract.keys())))
    else:
        output_contract = default_contract

    env = probe_environment()
    template_info = None
    starting_info = None
    baseline_snapshot: str | None = None
    warnings: list[str] = []

    if env["python_packages"].get("pptx"):
        if template_path and template_path.exists():
            try:
                template_info = inspect_pptx_structure(template_path, include_slides=False)
            except Exception as exc:
                warnings.append(f"Failed to inspect template {template_path.name}: {exc}")
        if starting_path and starting_path.exists():
            try:
                snap_dir = ensure_dir(work_dir / "snapshots")
                snap_path = snap_dir / "starting_baseline.pptx"
                if not snap_path.exists():
                    shutil.copy2(starting_path, snap_path)
                baseline_snapshot = snap_path.as_posix()
                starting_info = inspect_pptx_structure(starting_path, include_slides=True)
            except Exception as exc:
                warnings.append(f"Failed to inspect starting deck {starting_path.name}: {exc}")
    else:
        warnings.append("python-pptx is not installed; cannot inspect PPTX layouts or shapes.")

    # Check template/starting fonts against installed system fonts
    font_warnings: list[str] = []
    installed_lower = {f.lower() for f in env.get("installed_fonts_all", [])}
    if installed_lower:
        used: set[str] = set()
        if template_info:
            used.update(template_info.get("used_fonts", []))
        if starting_info:
            used.update(starting_info.get("used_fonts", []))
        for font_name in sorted(used):
            if font_name and font_name.lower() not in installed_lower and not font_name.startswith("+"):
                font_warnings.append(
                    f"Template/deck font '{font_name}' not found via fc-list; LibreOffice export may substitute it."
                )

    env_compact = {k: v for k, v in env.items() if k != "installed_fonts_all"}

    profile = {
        "case_id": case_data.get("case_id") or workorder_data.get("case_id") or "UNKNOWN_CASE",
        "mode": mode,
        "input_dir": input_dir.as_posix(),
        "output_contract": output_contract,
        "constraints": {
            "target_slide_count": target_slides,
            "audience": first_present(merged_meta, ["audience", "target_audience"]),
            "duration_minutes": first_present(
                merged_meta, ["duration_minutes", "time_minutes", "time_limit_minutes"]
            ),
            "language": first_present(merged_meta, ["language", "target_language"]),
            "instructions": first_present(merged_meta, ["edit_instructions", "instructions"]),
        },
        "template_path": template_path.as_posix() if template_path else None,
        "starting_deck_path": starting_path.as_posix() if starting_path else None,
        "baseline_snapshot_path": baseline_snapshot,
        "discovered_files": discovered,
        "case_raw": case_data,
        "workorder_raw": workorder_data,
        "material_summary_fields": material_meta,
        "task_md_excerpt": task_text[:2500],
        "template_info": template_info,
        "starting_deck_info": starting_info,
        "font_warnings": font_warnings,
        "warnings": warnings,
        "environment": env_compact,
    }

    atomic_write_json(out_json, profile)
    atomic_write_text(out_md, render_brief_md(profile))

    print(
        f"[inspect_case] case_id={profile['case_id']} mode={mode} "
        f"target_slides={target_slides} template={bool(template_path)} "
        f"starting_deck={bool(starting_path)} layouts={len((template_info or {}).get('layouts', []))} "
        f"out={out_json.as_posix()}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
