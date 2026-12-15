#!/usr/bin/env python3
"""Step 1: Inspect /input/case.json, task.md, workorders, input files, and runtime tools/fonts."""

from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any


TEMPLATE_HINTS = ("template", "master", "theme", "target", "模版", "模板", "母版", "标准")
SOURCE_DECK_HINTS = ("draft", "old", "origin", "start", "existing", "starting", "source_deck", "input_deck", "初稿", "原稿", "旧", "待改")
CONTAINER_KEYS = {"inputs", "input", "input_files", "files", "artifacts", "sources", "source_files", "materials", "assets", "data"}


def safe_read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        return {"_parse_error": str(exc)}


def safe_read_text(path: Path, max_chars: int = 12000) -> str:
    if not path.is_file():
        return ""
    txt = path.read_text(encoding="utf-8", errors="replace")
    if len(txt) > max_chars:
        return txt[:max_chars] + "\n...[truncated]"
    return txt


def load_presentation_safe(path: Path) -> Any:
    """Open .pptx or .potx safely in python-pptx (converting .potx content-type in memory)."""
    from pptx import Presentation  # type: ignore

    if path.suffix.lower() != ".potx":
        return Presentation(str(path))
    buf = io.BytesIO()
    with zipfile.ZipFile(path, "r") as zin, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                text = data.decode("utf-8", errors="replace")
                text = text.replace(
                    "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
                    "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
                )
                data = text.encode("utf-8")
            zout.writestr(item, data)
    buf.seek(0)
    return Presentation(buf)


def probe_python_pkg(name: str) -> str | None:
    try:
        mod = __import__(name)
        return str(getattr(mod, "__version__", "installed"))
    except Exception:
        return None


def probe_binary(names: list[str]) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def probe_fonts(fc_list_bin: str | None) -> dict[str, Any]:
    if not fc_list_bin:
        return {"available": False, "cjk_families": [], "latin_families": [], "total_families": 0}
    try:
        proc = subprocess.run(
            [fc_list_bin, ":", "family"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        families: set[str] = set()
        for line in proc.stdout.splitlines():
            for part in line.split(","):
                fam = part.strip()
                if fam:
                    families.add(fam)
        sorted_fams = sorted(families)
        cjk_keys = (
            "cjk", "han", "wenquanyi", "yahei", "simhei", "simsun", "song",
            "hei", "kai", "uming", "ukai", "pingfang", "noto sans sc", "noto serif sc",
        )
        latin_keys = (
            "carlito", "caladea", "liberation", "dejavu", "noto sans", "noto serif",
            "arial", "calibri", "times", "cambria", "helvetica", "ubuntu", "roboto",
        )
        cjk = [f for f in sorted_fams if any(k in f.lower() for k in cjk_keys)][:20]
        latin = [f for f in sorted_fams if any(k in f.lower() for k in latin_keys) and f not in cjk][:20]
        return {
            "available": True,
            "total_families": len(sorted_fams),
            "cjk_families": cjk,
            "latin_families": latin,
        }
    except Exception as exc:
        return {"available": False, "error": str(exc), "cjk_families": [], "latin_families": [], "total_families": 0}


def peek_pptx_meta(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"path": str(path), "size_bytes": path.stat().st_size}
    try:
        prs = load_presentation_safe(path)
        info["slide_count"] = len(prs.slides)
        info["layout_count"] = len(prs.slide_layouts)
        info["master_count"] = len(prs.slide_masters)
        info["width_in"] = round(prs.slide_width / 914400.0, 3)
        info["height_in"] = round(prs.slide_height / 914400.0, 3)
        non_empty_text_chars = 0
        for slide in prs.slides:
            for sh in slide.shapes:
                if sh.has_text_frame:
                    non_empty_text_chars += len(sh.text_frame.text.strip())
        info["total_text_chars"] = non_empty_text_chars
    except Exception as exc:
        info["peek_error"] = str(exc)
    return info


def collect_referenced_paths(obj: Any, acc: list[tuple[str, str]], prefix: str = "") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            collect_referenced_paths(v, acc, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            collect_referenced_paths(v, acc, f"{prefix}[{i}]")
    elif isinstance(obj, str) and len(obj) < 400:
        if re.search(r"\.(pptx|potx|pdf|png|jpe?g|svg|tiff?|md|txt|json|csv|tsv|xlsx|docx)\b", obj, re.I):
            acc.append((prefix, obj))


def resolve_input_ref(val: str, input_dir: Path, all_paths: list[Path]) -> str | None:
    p = Path(val)
    if p.is_absolute() and p.exists():
        return str(p.resolve())
    for base in (input_dir, input_dir / "artifacts"):
        cand = base / val
        if cand.exists():
            return str(cand.resolve())
    # Fallback: unique basename match under input_dir
    target_name = Path(val).name.lower()
    matches = [ap for ap in all_paths if ap.name.lower() == target_name]
    if matches:
        return str(matches[0].resolve())
    return None


def parse_output_contract_keys(case_data: Any) -> list[str]:
    if not isinstance(case_data, dict):
        return []
    oc = case_data.get("output_contract")
    if isinstance(oc, list):
        return [str(x) for x in oc if isinstance(x, str)]
    if isinstance(oc, dict):
        for k in ("required_fields", "fields", "required"):
            v = oc.get(k)
            if isinstance(v, list):
                return [str(x) for x in v if isinstance(x, str)]
            if isinstance(v, dict):
                return [str(x) for x in v.keys()]
        if isinstance(oc.get("properties"), dict) and oc["properties"]:
            return [str(x) for x in oc["properties"].keys()]
        schema = oc.get("schema")
        if isinstance(schema, dict):
            req = schema.get("required") or schema.get("properties")
            if isinstance(req, list):
                return [str(x) for x in req if isinstance(x, str)]
            if isinstance(req, dict):
                return [str(x) for x in req.keys()]
        meta_keys = {
            "required_fields", "fields", "required", "properties", "schema",
            "description", "format", "version", "type", "additionalProperties",
            "$schema", "title", "definitions", "$defs",
        }
        keys = [str(k) for k in oc.keys() if k not in meta_keys]
        if keys:
            return keys
    return []


def classify_inputs(input_dir: Path, case_data: Any, workorder_data: Any) -> dict[str, Any]:
    pptx_files: list[dict[str, Any]] = []
    pdf_files: list[str] = []
    image_files: list[str] = []
    text_data_files: list[str] = []
    other_files: list[str] = []
    all_files: list[Path] = []

    if input_dir.is_dir():
        for root, dirs, files in os.walk(input_dir):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for fname in sorted(files):
                if fname.startswith("."):
                    continue
                fpath = (Path(root) / fname).resolve()
                all_files.append(fpath)
                ext = fpath.suffix.lower()
                if ext in (".pptx", ".potx"):
                    pptx_files.append(peek_pptx_meta(fpath))
                elif ext == ".pdf":
                    pdf_files.append(str(fpath))
                elif ext in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".svg"):
                    image_files.append(str(fpath))
                elif ext in (".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".tsv", ".bib"):
                    if fname not in ("case.json", "task.md"):
                        text_data_files.append(str(fpath))
                else:
                    other_files.append(str(fpath))

    explicit_refs: list[tuple[str, str]] = []
    if case_data is not None:
        collect_referenced_paths(case_data, explicit_refs, "case")
    if workorder_data is not None:
        collect_referenced_paths(workorder_data, explicit_refs, "workorder")

    template_candidates: list[str] = []
    source_deck_candidates: list[str] = []

    # 1. Explicit keys from case.json / slide-workorder.json (prioritize filename .potx/template hints and inspect leaf key only)
    for key_path, val in explicit_refs:
        if not val.lower().endswith((".pptx", ".potx")):
            continue
        resolved = resolve_input_ref(val, input_dir, all_files)
        if not resolved:
            continue
        fname_l = Path(resolved).name.lower()
        leaf_key = re.sub(r"\[\d+\]$", "", key_path.split(".")[-1]).lower()
        is_tpl_by_name = fname_l.endswith(".potx") or any(h in fname_l for h in TEMPLATE_HINTS)
        is_tpl_by_key = leaf_key not in CONTAINER_KEYS and any(h in leaf_key for h in TEMPLATE_HINTS)
        is_src_by_key = leaf_key not in CONTAINER_KEYS and any(h in leaf_key for h in SOURCE_DECK_HINTS)
        is_src_by_name = any(h in fname_l for h in SOURCE_DECK_HINTS)

        if is_tpl_by_name or is_tpl_by_key:
            if resolved not in template_candidates:
                template_candidates.append(resolved)
        elif is_src_by_key or is_src_by_name:
            if resolved not in source_deck_candidates and resolved not in template_candidates:
                source_deck_candidates.append(resolved)

    # 2. Filename hints
    for meta in pptx_files:
        p = meta["path"]
        name_l = Path(p).name.lower()
        if p in template_candidates or p in source_deck_candidates:
            continue
        if any(h in name_l for h in TEMPLATE_HINTS) or p.lower().endswith(".potx"):
            template_candidates.append(p)
        elif any(h in name_l for h in SOURCE_DECK_HINTS):
            source_deck_candidates.append(p)

    # 3. Fallback by slide count & text density
    unassigned = [m for m in pptx_files if m["path"] not in template_candidates and m["path"] not in source_deck_candidates]
    if len(unassigned) == 1 and not template_candidates:
        template_candidates.append(unassigned[0]["path"])
    elif len(unassigned) >= 2:
        by_text = sorted(unassigned, key=lambda m: (m.get("slide_count", 999), m.get("total_text_chars", 999999)))
        if not template_candidates:
            template_candidates.append(by_text[0]["path"])
        for m in by_text[1:]:
            source_deck_candidates.append(m["path"])

    return {
        "pptx_files": pptx_files,
        "template_candidates": template_candidates,
        "source_deck_candidates": source_deck_candidates,
        "pdf_files": pdf_files,
        "image_files": image_files,
        "text_data_files": text_data_files,
        "other_files": other_files,
        "case_json_file_refs": [{"key": k, "value": v} for k, v in explicit_refs],
    }


def deep_find_keys(obj: Any, wanted: set[str], acc: dict[str, Any]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = k.lower()
            if kl in wanted and kl not in acc and v not in (None, ""):
                acc[kl] = v
            deep_find_keys(v, wanted, acc)
    elif isinstance(obj, list):
        for item in obj:
            deep_find_keys(item, wanted, acc)


def extract_constraints(case_data: Any, workorder_data: Any, task_text: str) -> dict[str, Any]:
    constraints: dict[str, Any] = {}
    wanted = {
        "case_id", "id", "title", "mode", "task_mode", "audience", "target_audience",
        "duration", "duration_minutes", "time_minutes", "time_limit_minutes",
        "slide_count", "target_slides", "target_slide_count", "total_slides",
        "min_slides", "max_slides", "aspect_ratio", "language", "target_language",
        "constraints", "requirements", "output_contract", "required_outputs",
        "expected_outputs", "edit_instructions",
    }
    if isinstance(workorder_data, dict):
        deep_find_keys(workorder_data, wanted, constraints)
    if isinstance(case_data, dict):
        for k in wanted:
            if k in case_data and k not in constraints:
                constraints[k] = case_data[k]
        deep_find_keys(case_data, wanted, constraints)

    oc_keys = parse_output_contract_keys(case_data)
    if oc_keys:
        constraints["output_contract_keys"] = oc_keys

    slide_match = re.findall(r"(\d+\s*[-–~至到]\s*\d+\s*(?:页|张|slides?)|\d+\s*(?:页|张|slides?))", task_text, re.I)
    time_match = re.findall(r"(\d+\s*(?:分钟|min(?:utes?)?))", task_text, re.I)
    if slide_match:
        constraints["task_md_slide_mentions"] = sorted(set(slide_match))[:6]
    if time_match:
        constraints["task_md_time_mentions"] = sorted(set(time_match))[:6]
    return constraints


def find_aux_files(input_dir: Path) -> dict[str, str | None]:
    workorder = None
    for cand in (
        input_dir / "artifacts" / "slide-workorder.json",
        input_dir / "slide-workorder.json",
        input_dir / "workorder.json",
    ):
        if cand.is_file():
            workorder = str(cand.resolve())
            break
    material = None
    for cand in (input_dir / "material.json", input_dir / "artifacts" / "material.json"):
        if cand.is_file():
            material = str(cand.resolve())
            break
    resources_yaml = None
    for cand in (
        Path("/environment/resources.yaml"),
        Path("environment/resources.yaml"),
        input_dir / "resources.yaml",
        input_dir.parent / "environment" / "resources.yaml",
    ):
        if cand.is_file():
            resources_yaml = str(cand.resolve())
            break
    return {
        "workorder_path": workorder,
        "material_json_path": material,
        "resources_yaml_path": resources_yaml,
    }


def render_brief_md(brief: dict[str, Any]) -> str:
    c = brief.get("constraints", {})
    inp = brief.get("inputs", {})
    tools = brief.get("tools", {})
    fonts = brief.get("fonts", {})
    lines = [
        f"# Case Brief: `{brief.get('case_id') or '(unknown)'}`",
        f"- **Templates**: `{inp.get('template_candidates')}`",
        f"- **Source decks**: `{inp.get('source_deck_candidates')}`",
        f"- **PDFs**: `{inp.get('pdf_files')}`",
        f"- **Standalone images**: `{len(inp.get('image_files', []))}` | **Text/Data files**: `{inp.get('text_data_files')}`",
        f"- **Auxiliary**: `workorder={brief.get('aux_files', {}).get('workorder_path')}`, `material={brief.get('aux_files', {}).get('material_json_path')}`, `resources_yaml={brief.get('aux_files', {}).get('resources_yaml_path')}`",
        f"- **Output contract keys**: `{c.get('output_contract_keys') or []}`",
        f"- **Slide count / Duration / Language / Audience**: slides=`{c.get('target_slide_count') or c.get('slide_count') or c.get('task_md_slide_mentions')}`, time=`{c.get('duration_minutes') or c.get('duration') or c.get('task_md_time_mentions')}`, lang=`{c.get('language') or c.get('target_language')}`, audience=`{c.get('audience') or c.get('target_audience')}`",
        f"- **Tools**: `pptx={bool(tools.get('python_pptx'))}`, `pymupdf={bool(tools.get('pymupdf'))}`, `soffice={bool(tools.get('soffice'))}`, `pdftoppm={bool(tools.get('pdftoppm'))}`, `pdffonts={bool(tools.get('pdffonts'))}`, `fc_list={bool(tools.get('fc_list'))}`",
        f"- **Fonts sample**: CJK=`{fonts.get('cjk_families', [])[:5]}` | Latin=`{fonts.get('latin_families', [])[:5]}`",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect case contract, input files, and environment tools.")
    parser.add_argument("--case", default="/input/case.json", help="Path to case.json")
    parser.add_argument("--task", default="/input/task.md", help="Path to task.md")
    parser.add_argument("--input-dir", default="/input", help="Root input directory")
    parser.add_argument("--out", default="/app/work/case_brief.json", help="Output JSON brief path")
    args = parser.parse_args()

    case_path = Path(args.case)
    task_path = Path(args.task)
    input_dir = Path(args.input_dir)

    case_data = safe_read_json(case_path)
    task_text = safe_read_text(task_path)
    aux_files = find_aux_files(input_dir)
    workorder_data = safe_read_json(Path(aux_files["workorder_path"])) if aux_files["workorder_path"] else None

    case_id = ""
    if isinstance(case_data, dict):
        case_id = str(case_data.get("case_id") or case_data.get("id") or "")
    if not case_id and isinstance(workorder_data, dict):
        case_id = str(workorder_data.get("case_id") or "")

    fc_list_bin = probe_binary(["fc-list"])
    tools = {
        "python_version": sys.version.split()[0],
        "python_pptx": probe_python_pkg("pptx"),
        "pymupdf": probe_python_pkg("pymupdf") or probe_python_pkg("fitz"),
        "pillow": probe_python_pkg("PIL"),
        "lxml": probe_python_pkg("lxml"),
        "soffice": probe_binary(["soffice", "libreoffice"]),
        "pdftoppm": probe_binary(["pdftoppm"]),
        "pdffonts": probe_binary(["pdffonts"]),
        "pdftotext": probe_binary(["pdftotext"]),
        "pdfimages": probe_binary(["pdfimages"]),
        "fc_list": fc_list_bin,
        "tesseract": probe_binary(["tesseract"]),
        "rsvg_convert": probe_binary(["rsvg-convert", "inkscape"]),
    }

    brief = {
        "case_id": case_id,
        "case_json_exists": case_path.is_file(),
        "task_md_exists": task_path.is_file(),
        "aux_files": aux_files,
        "constraints": extract_constraints(case_data, workorder_data, task_text),
        "inputs": classify_inputs(input_dir, case_data, workorder_data),
        "tools": tools,
        "fonts": probe_fonts(fc_list_bin),
        "case_json_top_keys": list(case_data.keys()) if isinstance(case_data, dict) else [],
        "workorder_summary": workorder_data if isinstance(workorder_data, dict) else None,
        "task_md_excerpt": task_text[:2500],
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path = out_path.with_suffix(".md")
    md_path.write_text(render_brief_md(brief), encoding="utf-8")

    inp = brief["inputs"]
    print(f"[inspect_case] case_id={case_id or '(unknown)'} -> {out_path} (+ {md_path.name})")
    print(f"  templates={inp['template_candidates']}")
    print(f"  source_decks={inp['source_deck_candidates']}")
    print(f"  pdfs={len(inp['pdf_files'])}, images={len(inp['image_files'])}, text_data={len(inp['text_data_files'])}")
    print(f"  output_contract_keys={brief['constraints'].get('output_contract_keys', [])}")
    print(
        "  tools: "
        + ", ".join(f"{k}={'OK' if v else 'NO'}" for k, v in tools.items() if k != "python_version")
    )
    print(
        f"  fonts: total={brief['fonts']['total_families']}, "
        f"cjk_sample={brief['fonts']['cjk_families'][:4]}, latin_sample={brief['fonts']['latin_families'][:4]}"
    )


if __name__ == "__main__":
    main()
