#!/usr/bin/env python3
"""Inspect Harbor /input case contract, workorder constraints, PPTX templates/decks, and runtime tools."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

EMU_PER_INCH = 914400.0


def safe_read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def extract_contract_fields(contract: Any) -> list[str]:
    if isinstance(contract, list):
        return [str(x) for x in contract if isinstance(x, (str, int))]
    if isinstance(contract, dict):
        if isinstance(contract.get("required"), list):
            return [str(x) for x in contract["required"]]
        if isinstance(contract.get("fields"), dict):
            return list(contract["fields"].keys())
        if isinstance(contract.get("properties"), dict):
            return list(contract["properties"].keys())
        return [k for k in contract.keys() if k not in ("type", "description", "format", "schema_version")]
    return []


def collect_paths_from_obj(obj: Any, base_dir: Path, out: list[Path]) -> None:
    if isinstance(obj, str):
        if len(obj) < 300 and any(obj.lower().endswith(ext) for ext in (
            ".pdf", ".pptx", ".ppt", ".md", ".txt", ".json", ".yaml", ".yml",
            ".png", ".jpg", ".jpeg", ".svg", ".csv", ".tsv", ".docx",
        )):
            p = Path(obj)
            out.append(p if p.is_absolute() else (base_dir / p))
    elif isinstance(obj, list):
        for item in obj:
            collect_paths_from_obj(item, base_dir, out)
    elif isinstance(obj, dict):
        for v in obj.values():
            collect_paths_from_obj(v, base_dir, out)


def discover_input_files(input_dir: Path, case_data: dict[str, Any], case_dir: Path) -> dict[str, list[str]]:
    seen: set[str] = set()
    all_files: list[Path] = []

    def add_file(p: Path) -> None:
        if not p.exists() or not p.is_file():
            return
        rp = str(p.resolve())
        if rp not in seen:
            seen.add(rp)
            all_files.append(p)

    for root in (input_dir, case_dir):
        if root.exists() and root.is_dir():
            for fp in sorted(root.rglob("*")):
                if fp.is_file():
                    add_file(fp)

    hinted: list[Path] = []
    collect_paths_from_obj(case_data, case_dir, hinted)
    for hp in hinted:
        add_file(hp)

    cats: dict[str, list[str]] = {
        "paper_pdfs": [],
        "paper_texts": [],
        "template_pptx": [],
        "starting_deck_pptx": [],
        "other_pptx": [],
        "workorder_jsons": [],
        "material_jsons": [],
        "figure_images": [],
        "data_tables": [],
        "other_files": [],
    }

    for fp in all_files:
        s = str(fp)
        name_l = fp.name.lower()
        ext = fp.suffix.lower()
        if ext == ".pdf":
            cats["paper_pdfs"].append(s)
        elif ext == ".pptx":
            if any(k in name_l for k in ("template", "master", "theme", "blank")):
                cats["template_pptx"].append(s)
            elif any(k in name_l for k in ("start", "draft", "deck", "existing", "initial", "base", "source")):
                cats["starting_deck_pptx"].append(s)
            else:
                cats["other_pptx"].append(s)
        elif ext == ".json":
            if name_l == "case.json":
                continue
            elif "workorder" in name_l or "spec" in name_l or "constraint" in name_l:
                cats["workorder_jsons"].append(s)
            elif "material" in name_l or "paper" in name_l or "source" in name_l:
                cats["material_jsons"].append(s)
            else:
                cats["other_files"].append(s)
        elif ext in (".md", ".txt", ".rst"):
            if name_l != "task.md":
                cats["paper_texts"].append(s)
        elif ext in (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".svg"):
            cats["figure_images"].append(s)
        elif ext in (".csv", ".tsv", ".xlsx"):
            cats["data_tables"].append(s)
        else:
            cats["other_files"].append(s)

    return cats


def extract_theme_info(prs: Any) -> dict[str, Any]:
    """Extract major/minor fonts and theme color palette from slide master XML."""
    info: dict[str, Any] = {"major_font": None, "minor_font": None, "colors": {}}
    try:
        ns_a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
        for master in prs.slide_masters:
            for rel in master.part.rels.values():
                if "theme" in str(rel.reltype).lower():
                    root = rel.target_part._element
                    if root is None:
                        from lxml import etree
                        root = etree.fromstring(rel.target_part.blob)
                    major = root.find(f".//{ns_a}majorFont/{ns_a}latin")
                    minor = root.find(f".//{ns_a}minorFont/{ns_a}latin")
                    if major is not None and major.get("typeface"):
                        info["major_font"] = major.get("typeface")
                    if minor is not None and minor.get("typeface"):
                        info["minor_font"] = minor.get("typeface")
                    clr_scheme = root.find(f".//{ns_a}clrScheme")
                    if clr_scheme is not None:
                        for child in clr_scheme:
                            tag = child.tag.split("}")[-1]
                            srgb = child.find(f"{ns_a}srgbClr")
                            sys_clr = child.find(f"{ns_a}sysClr")
                            if srgb is not None and srgb.get("val"):
                                info["colors"][tag] = "#" + srgb.get("val")
                            elif sys_clr is not None and sys_clr.get("lastClr"):
                                info["colors"][tag] = "#" + sys_clr.get("lastClr")
                    break
    except Exception:
        pass
    return info


def inspect_pptx(pptx_path: Path) -> dict[str, Any]:
    """Introspect a PPTX template or starting deck: dimensions, theme, layouts, placeholders, slides, fonts."""
    report: dict[str, Any] = {"path": str(pptx_path), "readable": False}
    try:
        from pptx import Presentation
    except Exception as exc:
        report["error"] = f"python-pptx unavailable: {exc}"
        return report

    try:
        prs = Presentation(str(pptx_path))
    except Exception as exc:
        report["error"] = f"Failed to open PPTX: {exc}"
        return report

    w_in = round(prs.slide_width / EMU_PER_INCH, 3)
    h_in = round(prs.slide_height / EMU_PER_INCH, 3)
    ratio = round(w_in / h_in, 3) if h_in else None
    aspect = "16:9" if ratio and abs(ratio - 16 / 9) < 0.08 else ("4:3" if ratio and abs(ratio - 4 / 3) < 0.08 else str(ratio))

    theme = extract_theme_info(prs)
    fonts_used: set[str] = set()
    for f in (theme.get("major_font"), theme.get("minor_font")):
        if f and not f.startswith("+"):
            fonts_used.add(f)

    layouts_info: list[dict[str, Any]] = []
    for idx, layout in enumerate(prs.slide_layouts):
        phs: list[dict[str, Any]] = []
        for ph in layout.placeholders:
            ph_type_obj = ph.placeholder_format.type
            ph_type = getattr(ph_type_obj, "name", str(ph_type_obj))
            font_name = None
            font_size = None
            if ph.has_text_frame and ph.text_frame.paragraphs:
                p0 = ph.text_frame.paragraphs[0]
                if p0.font.name:
                    font_name = p0.font.name
                    if not font_name.startswith("+"):
                        fonts_used.add(font_name)
                if p0.font.size:
                    font_size = round(p0.font.size.pt, 1)
            phs.append({
                "idx": ph.placeholder_format.idx,
                "name": ph.name,
                "type": ph_type,
                "left_in": round(ph.left / EMU_PER_INCH, 3),
                "top_in": round(ph.top / EMU_PER_INCH, 3),
                "width_in": round(ph.width / EMU_PER_INCH, 3),
                "height_in": round(ph.height / EMU_PER_INCH, 3),
                "font_name": font_name,
                "font_size_pt": font_size,
            })
        layouts_info.append({
            "layout_index": idx,
            "name": layout.name,
            "placeholder_count": len(phs),
            "placeholders": phs,
        })

    slides_info: list[dict[str, Any]] = []
    for s_idx, slide in enumerate(prs.slides, start=1):
        title_txt = ""
        text_snippets: list[str] = []
        img_count = 0
        tbl_count = 0
        for shape in slide.shapes:
            if shape.has_table:
                tbl_count += 1
            if shape.shape_type == 13:  # PICTURE
                img_count += 1
            if shape.has_text_frame:
                raw = shape.text_frame.text.strip()
                if raw:
                    if shape.is_placeholder and shape.placeholder_format.idx == 0 and not title_txt:
                        title_txt = raw.splitlines()[0][:120]
                    else:
                        text_snippets.append(raw.replace("\n", " ")[:120])
                for para in shape.text_frame.paragraphs:
                    if para.font.name and not para.font.name.startswith("+"):
                        fonts_used.add(para.font.name)
                    for run in para.runs:
                        if run.font.name and not run.font.name.startswith("+"):
                            fonts_used.add(run.font.name)
        notes_txt = ""
        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes_txt = slide.notes_slide.notes_text_frame.text.strip()
        except Exception:
            pass
        slides_info.append({
            "slide_number": s_idx,
            "layout_name": slide.slide_layout.name if slide.slide_layout else None,
            "title": title_txt,
            "shape_count": len(slide.shapes),
            "image_count": img_count,
            "table_count": tbl_count,
            "has_notes": bool(notes_txt),
            "notes_preview": notes_txt[:100] if notes_txt else "",
            "text_preview": " | ".join(text_snippets[:3])[:200],
        })

    report.update({
        "readable": True,
        "slide_width_in": w_in,
        "slide_height_in": h_in,
        "aspect_ratio": aspect,
        "theme": theme,
        "layout_count": len(layouts_info),
        "layouts": layouts_info,
        "existing_slide_count": len(slides_info),
        "existing_slides": slides_info,
        "fonts_used": sorted(fonts_used),
    })
    return report


def probe_environment(template_fonts: set[str]) -> dict[str, Any]:
    tools: dict[str, str | None] = {}
    for cmd in ("soffice", "libreoffice", "pdftoppm", "pdftotext", "pdftohtml", "tesseract", "fc-list"):
        found = shutil.which(cmd)
        if not found and cmd == "soffice" and os.name == "nt":
            for cand in (
                r"C:\Program Files\LibreOffice\program\soffice.exe",
                r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
            ):
                if Path(cand).exists():
                    found = cand
                    break
        tools[cmd] = found

    import importlib.util

    py_mods: dict[str, bool] = {}
    for mod in ("pptx", "pymupdf", "fitz", "pdfplumber", "PIL", "matplotlib", "numpy", "lxml"):
        try:
            py_mods[mod] = importlib.util.find_spec(mod) is not None
        except Exception:
            py_mods[mod] = False

    installed_fonts: list[str] = []
    if tools.get("fc-list"):
        try:
            proc = subprocess.run(
                [tools["fc-list"], ":", "family"],
                capture_output=True, text=True, timeout=10, check=False,
            )
            fams: set[str] = set()
            for line in proc.stdout.splitlines():
                for part in line.split(","):
                    name = part.strip()
                    if name:
                        fams.add(name)
            installed_fonts = sorted(fams)
        except Exception:
            pass

    installed_lower = {f.lower(): f for f in installed_fonts}
    missing_fonts: list[str] = []
    suggested_fallbacks: dict[str, str] = {}
    preferred_fallbacks = [
        "Carlito", "Liberation Sans", "DejaVu Sans", "Noto Sans",
        "Noto Sans CJK SC", "WenQuanYi Zen Hei", "Arial", "Calibri",
    ]
    default_fb = next((installed_lower[p.lower()] for p in preferred_fallbacks if p.lower() in installed_lower), None)
    if installed_fonts:
        for tf in sorted(template_fonts):
            if tf.lower() not in installed_lower:
                missing_fonts.append(tf)
                if tf.lower() == "calibri" and "carlito" in installed_lower:
                    suggested_fallbacks[tf] = installed_lower["carlito"]
                elif tf.lower() == "arial" and "liberation sans" in installed_lower:
                    suggested_fallbacks[tf] = installed_lower["liberation sans"]
                elif tf.lower() in ("times new roman", "cambria") and "liberation serif" in installed_lower:
                    suggested_fallbacks[tf] = installed_lower["liberation serif"]
                elif default_fb:
                    suggested_fallbacks[tf] = default_fb

    return {
        "python_version": sys.version.split()[0],
        "tools": tools,
        "python_modules": py_mods,
        "installed_font_count": len(installed_fonts),
        "sample_installed_fonts": installed_fonts[:30],
        "missing_template_fonts": missing_fonts,
        "suggested_font_fallbacks": suggested_fallbacks,
    }


def extract_constraints(
    case_data: dict[str, Any],
    workorders: list[dict[str, Any]],
    task_text: str,
) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for src in [case_data] + workorders:
        if not isinstance(src, dict):
            continue
        for key in (
            "mode", "task_mode", "action", "audience", "target_audience",
            "duration_minutes", "time_limit_minutes", "talk_duration",
            "slide_count", "target_slide_count", "min_slides", "max_slides",
            "slide_budget", "language", "template_policy", "source_policy",
            "required_outputs", "editable_output_path", "pdf_output_path",
            "constraints", "requirements", "deck_requirements",
        ):
            if key in src and src[key] is not None:
                merged[key] = src[key]

    # Lightweight regex extraction from task_text if numeric constraints aren't in JSON
    if "slide_count" not in merged and "max_slides" not in merged and task_text:
        m = re.search(r"(\d+)\s*(?:[-~–—至到]\s*(\d+)\s*)?(?:slides?|页|张幻灯片)", task_text, re.I)
        if m:
            if m.group(2):
                merged["inferred_min_slides_from_task"] = int(m.group(1))
                merged["inferred_max_slides_from_task"] = int(m.group(2))
            else:
                merged["inferred_slide_count_from_task"] = int(m.group(1))
    if "duration_minutes" not in merged and task_text:
        m = re.search(r"(\d+)\s*(?:min(?:ute)?s?|分钟)", task_text, re.I)
        if m:
            merged["inferred_duration_minutes_from_task"] = int(m.group(1))

    return merged


def inspect_case(case_path: Path, task_path: Path, input_dir: Path) -> dict[str, Any]:
    case_data = safe_read_json(case_path) if case_path.exists() else {}
    if not isinstance(case_data, dict):
        case_data = {}

    task_text = task_path.read_text(encoding="utf-8", errors="replace") if task_path.exists() else ""
    files = discover_input_files(input_dir, case_data, case_path.parent)

    workorders: list[dict[str, Any]] = []
    for wp in files["workorder_jsons"]:
        obj = safe_read_json(Path(wp))
        if isinstance(obj, dict):
            workorders.append({"_file": wp, **obj})

    materials_meta: list[dict[str, Any]] = []
    for mp in files["material_jsons"]:
        obj = safe_read_json(Path(mp))
        if isinstance(obj, dict):
            materials_meta.append({"_file": mp, "keys": list(obj.keys())})

    pptx_inspections: dict[str, Any] = {}
    all_template_fonts: set[str] = set()
    for cat in ("template_pptx", "starting_deck_pptx", "other_pptx"):
        for pp in files[cat]:
            info = inspect_pptx(Path(pp))
            pptx_inspections[pp] = info
            for f in info.get("fonts_used") or []:
                all_template_fonts.add(f)

    # Disambiguate other_pptx if template/starting deck weren't named explicitly
    if not files["template_pptx"] and not files["starting_deck_pptx"] and files["other_pptx"]:
        for pp in list(files["other_pptx"]):
            sc = pptx_inspections.get(pp, {}).get("existing_slide_count", 0)
            if sc <= 1:
                files["template_pptx"].append(pp)
            else:
                files["starting_deck_pptx"].append(pp)

    contract = case_data.get("output_contract")
    contract_fields = extract_contract_fields(contract)
    constraints = extract_constraints(case_data, workorders, task_text)
    env = probe_environment(all_template_fonts)

    return {
        "case_id": case_data.get("case_id") or case_data.get("id") or (case_path.stem if case_path.exists() else "UNKNOWN_CASE"),
        "case_json_found": case_path.exists(),
        "task_md_found": bool(task_text),
        "output_contract_raw": contract,
        "output_contract_fields": contract_fields,
        "mandatory_envelope_fields": ["case_id", "status", "sources", "uncertainty", "change_records"],
        "constraints": constraints,
        "discovered_files": files,
        "workorders": workorders,
        "materials_overview": materials_meta,
        "pptx_inspections": pptx_inspections,
        "environment": env,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect Harbor PPTX case inputs, templates, fonts, and contract.")
    parser.add_argument("--case", default="/input/case.json", help="Path to case.json")
    parser.add_argument("--task", default="/input/task.md", help="Path to task.md")
    parser.add_argument("--input-dir", default="/input", help="Input root directory")
    parser.add_argument("--out", default="/app/work/case_brief.json", help="Output JSON path")
    args = parser.parse_args()

    brief = inspect_case(Path(args.case), Path(args.task), Path(args.input_dir))
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(brief, indent=2, ensure_ascii=False), encoding="utf-8")

    # Compact stdout summary to preserve agent context budget
    summary = {
        "case_id": brief["case_id"],
        "brief_path": str(out_path),
        "output_contract_fields": brief["output_contract_fields"],
        "constraints": brief["constraints"],
        "paper_pdfs": brief["discovered_files"]["paper_pdfs"],
        "paper_texts": brief["discovered_files"]["paper_texts"],
        "template_pptx": brief["discovered_files"]["template_pptx"],
        "starting_deck_pptx": brief["discovered_files"]["starting_deck_pptx"],
        "pptx_summary": {
            k: {
                "aspect": v.get("aspect_ratio"),
                "layouts": [(l["layout_index"], l["name"], len(l["placeholders"])) for l in v.get("layouts", [])],
                "existing_slides": v.get("existing_slide_count"),
                "fonts_used": v.get("fonts_used"),
            }
            for k, v in brief["pptx_inspections"].items()
        },
        "missing_template_fonts": brief["environment"]["missing_template_fonts"],
        "suggested_font_fallbacks": brief["environment"]["suggested_font_fallbacks"],
        "office_renderer": brief["environment"]["tools"].get("soffice") or brief["environment"]["tools"].get("libreoffice"),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
