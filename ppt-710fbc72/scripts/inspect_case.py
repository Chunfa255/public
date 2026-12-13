#!/usr/bin/env python3
"""Step 1: Inspect /input/case.json, task.md, input directory files, and installed tools/fonts."""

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


TEMPLATE_HINTS = ("template", "master", "theme", "target", "模版", "模板", "母版", "标准")
SOURCE_DECK_HINTS = ("draft", "source", "old", "origin", "input", "start", "existing", "初稿", "原稿", "旧", "待改")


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
        cjk_keys = ("cjk", "han", "wenquanyi", "yahei", "simhei", "simsun", "song", "hei", "kai", "uming", "ukai", "pingfang", "noto sans sc", "noto serif sc")
        latin_keys = ("carlito", "caladea", "liberation", "dejavu", "noto sans", "noto serif", "arial", "calibri", "times", "cambria", "helvetica", "ubuntu", "roboto")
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
        from pptx import Presentation  # type: ignore

        prs = Presentation(str(path))
        info["slide_count"] = len(prs.slides)
        info["layout_count"] = len(prs.slide_layouts)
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
        if re.search(r"\.(pptx|potx|pdf|png|jpe?g|svg|tiff?|md|txt|json|csv|xlsx|docx)\b", obj, re.I):
            acc.append((prefix, obj))


def classify_inputs(input_dir: Path, case_data: Any) -> dict[str, Any]:
    pptx_files: list[dict[str, Any]] = []
    pdf_files: list[str] = []
    image_files: list[str] = []
    text_data_files: list[str] = []
    other_files: list[str] = []

    if input_dir.is_dir():
        for root, dirs, files in os.walk(input_dir):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for fname in sorted(files):
                if fname.startswith("."):
                    continue
                fpath = Path(root) / fname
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

    # Extract explicit path references from case.json
    explicit_refs: list[tuple[str, str]] = []
    if case_data is not None:
        collect_referenced_paths(case_data, explicit_refs)

    # Heuristic role assignment for PPTX files (template vs source_deck)
    template_candidates: list[str] = []
    source_deck_candidates: list[str] = []

    # 1. Check explicit keys in case.json first
    for key_path, val in explicit_refs:
        if not val.lower().endswith((".pptx", ".potx")):
            continue
        kl = key_path.lower()
        resolved = str((input_dir / val).resolve()) if not Path(val).is_absolute() and (input_dir / val).exists() else val
        if any(h in kl for h in TEMPLATE_HINTS):
            if resolved not in template_candidates:
                template_candidates.append(resolved)
        elif any(h in kl for h in SOURCE_DECK_HINTS):
            if resolved not in source_deck_candidates:
                source_deck_candidates.append(resolved)

    # 2. Fall back to filename hints and slide/text heuristics
    for meta in pptx_files:
        p = meta["path"]
        name_l = Path(p).name.lower()
        if p in template_candidates or p in source_deck_candidates:
            continue
        if any(h in name_l for h in TEMPLATE_HINTS) or p.lower().endswith(".potx"):
            template_candidates.append(p)
        elif any(h in name_l for h in SOURCE_DECK_HINTS):
            source_deck_candidates.append(p)

    # 3. If multiple PPTX remain unassigned, fewer slides / less text -> template, more text -> source deck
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


def extract_constraints(case_data: Any, task_text: str) -> dict[str, Any]:
    constraints: dict[str, Any] = {}
    if isinstance(case_data, dict):
        for k in (
            "case_id",
            "id",
            "title",
            "audience",
            "duration",
            "duration_minutes",
            "slide_count",
            "target_slides",
            "min_slides",
            "max_slides",
            "aspect_ratio",
            "language",
            "constraints",
            "requirements",
            "output_contract",
            "required_outputs",
            "expected_outputs",
        ):
            if k in case_data:
                constraints[k] = case_data[k]
    # Also scan task.md for numeric slide-count / duration cues
    slide_match = re.findall(r"(\d+\s*[-–~至到]\s*\d+\s*(?:页|张|slides?)|\d+\s*(?:页|张|slides?))", task_text, re.I)
    time_match = re.findall(r"(\d+\s*(?:分钟|min(?:utes?)?))", task_text, re.I)
    if slide_match:
        constraints["task_md_slide_mentions"] = sorted(set(slide_match))[:6]
    if time_match:
        constraints["task_md_time_mentions"] = sorted(set(time_match))[:6]
    return constraints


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

    case_id = ""
    if isinstance(case_data, dict):
        case_id = str(case_data.get("case_id") or case_data.get("id") or "")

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
        "constraints": extract_constraints(case_data, task_text),
        "inputs": classify_inputs(input_dir, case_data),
        "tools": tools,
        "fonts": probe_fonts(fc_list_bin),
        "case_json_top_keys": list(case_data.keys()) if isinstance(case_data, dict) else [],
        "task_md_excerpt": task_text[:2500],
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")

    # Compact stdout summary for token efficiency
    inp = brief["inputs"]
    print(f"[inspect_case] case_id={case_id or '(unknown)'} -> {out_path}")
    print(f"  templates={inp['template_candidates']}")
    print(f"  source_decks={inp['source_deck_candidates']}")
    print(f"  pdfs={len(inp['pdf_files'])}, images={len(inp['image_files'])}, text_data={len(inp['text_data_files'])}")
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
