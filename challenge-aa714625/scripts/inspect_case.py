#!/usr/bin/env python3
"""Inspect /input/case.json, task.md, environment resources, and candidate artwork inputs."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.dont_write_bytecode = True


def _has_cjk(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF or 0x3000 <= code <= 0x303F:
            return True
    return False


def _probe_python_module(mod_name: str) -> bool:
    try:
        __import__(mod_name)
        return True
    except Exception:
        return False


def _probe_tools() -> Dict[str, Any]:
    cli_bins = {}
    for name, cands in [
        ("ghostscript", ("gs", "gswin64c", "gswin32c")),
        ("pdffonts", ("pdffonts",)),
        ("pdfinfo", ("pdfinfo",)),
        ("pdftotext", ("pdftotext",)),
        ("pdftoppm", ("pdftoppm",)),
        ("fc_list", ("fc-list",)),
    ]:
        found = None
        for c in cands:
            p = shutil.which(c)
            if p:
                found = p
                break
        cli_bins[name] = found

    py_mods = {
        "matplotlib": _probe_python_module("matplotlib"),
        "numpy": _probe_python_module("numpy"),
        "PIL": _probe_python_module("PIL"),
        "pymupdf": _probe_python_module("pymupdf") or _probe_python_module("fitz"),
        "pypdf": _probe_python_module("pypdf"),
    }
    return {"cli_tools": cli_bins, "python_modules": py_mods}


def _find_resources_yaml(input_dir: Path) -> Optional[Path]:
    for cand in (
        Path("/environment/resources.yaml"),
        Path("/app/environment/resources.yaml"),
        input_dir / "environment" / "resources.yaml",
        input_dir.parent / "environment" / "resources.yaml",
    ):
        if cand.is_file():
            return cand
    return None


def _is_likely_requirements_json(path: Path, data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    name = path.name.lower()
    if name == "case.json":
        return False
    req_tokens = {
        "file_name", "filename", "format", "file_format", "dpi", "resolution_dpi",
        "width_mm", "height_mm", "size_mm", "dimensions", "color_mode", "color_space",
        "compression", "min_line_width_pt", "allow_transparency", "max_file_size_mb",
        "requirements", "export_spec", "spec",
    }
    keys_low = {str(k).lower() for k in data.keys()}
    if keys_low & req_tokens:
        return True
    if any(t in name for t in ("req", "spec", "config", "export", "rule", "journal")):
        return True
    return False


def _inspect_plot_script(path: Path) -> Dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    has_make_figure = bool(re.search(r"def\s+make_figure\s*\(", text))
    has_cjk = _has_cjk(text)
    has_alpha = bool(re.search(r"\balpha\s*=", text))
    has_cbar = "colorbar" in text
    has_plt_show = "plt.show(" in text or ".show(" in text
    return {
        "path": str(path),
        "name": path.name,
        "bytes": path.stat().st_size,
        "has_make_figure": has_make_figure,
        "cjk_detected": has_cjk,
        "mentions_alpha": has_alpha,
        "mentions_colorbar": has_cbar,
        "mentions_show": has_plt_show,
    }


def inspect_case(case_path: Path, task_path: Path, input_dir: Path) -> Dict[str, Any]:
    case_json: Dict[str, Any] = {}
    case_id = "UNKNOWN_CASE"
    output_contract: Any = None

    if case_path.is_file():
        try:
            case_json = json.loads(case_path.read_text(encoding="utf-8-sig"))
            case_id = str(case_json.get("case_id") or case_json.get("id") or case_id)
            output_contract = case_json.get("output_contract")
        except Exception as exc:
            case_json = {"_parse_error": str(exc)}

    task_md_text = ""
    if task_path.is_file():
        task_md_text = task_path.read_text(encoding="utf-8", errors="replace")

    all_files: List[Path] = sorted([p for p in input_dir.rglob("*") if p.is_file()]) if input_dir.is_dir() else []
    req_candidates: List[Dict[str, Any]] = []
    script_candidates: List[Dict[str, Any]] = []
    other_files: List[str] = []

    for p in all_files:
        rel = str(p.relative_to(input_dir)).replace("\\", "/")
        ext = p.suffix.lower()
        if ext == ".json":
            if p.name.lower() == "case.json":
                continue
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
                if _is_likely_requirements_json(p, data):
                    req_candidates.append({
                        "path": str(p),
                        "relpath": rel,
                        "top_keys": list(data.keys())[:25] if isinstance(data, dict) else [],
                    })
                else:
                    other_files.append(rel)
            except Exception:
                other_files.append(rel)
        elif ext == ".py":
            info = _inspect_plot_script(p)
            info["relpath"] = rel
            script_candidates.append(info)
        else:
            other_files.append(rel)

    # Sort scripts so make_figure() definitions come first
    script_candidates.sort(key=lambda x: (not x["has_make_figure"], x["relpath"]))

    # Also check explicit paths referenced inside case.json
    explicit_req = None
    explicit_script = None
    for k, v in (case_json.items() if isinstance(case_json, dict) else []):
        if isinstance(v, str):
            vl = v.lower()
            if vl.endswith(".json") and "case.json" not in vl and any(t in k.lower() for t in ("req", "spec", "config", "rule")):
                explicit_req = v
            elif vl.endswith(".py") and any(t in k.lower() for t in ("script", "plot", "figure", "code", "source")):
                explicit_script = v

    recommended_req = explicit_req or (req_candidates[0]["path"] if req_candidates else None)
    recommended_script = explicit_script or (script_candidates[0]["path"] if script_candidates else None)

    res_yaml = _find_resources_yaml(input_dir)
    tools = _probe_tools()

    return {
        "case_id": case_id,
        "case_json_path": str(case_path) if case_path.is_file() else None,
        "task_md_path": str(task_path) if task_path.is_file() else None,
        "resources_yaml_path": str(res_yaml) if res_yaml else None,
        "output_contract": output_contract,
        "case_json_keys": list(case_json.keys()) if isinstance(case_json, dict) else [],
        "recommended_requirements_json": recommended_req,
        "recommended_plot_script": recommended_script,
        "requirements_candidates": req_candidates,
        "plot_script_candidates": script_candidates,
        "other_input_files": other_files[:40],
        "task_md_excerpt": task_md_text[:1800],
        "runtime_tools": tools,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Inspect case contract and locate requirements JSON + plot script.")
    ap.add_argument("--case", default="/input/case.json", help="Path to case.json")
    ap.add_argument("--task", default="/input/task.md", help="Path to task.md")
    ap.add_argument("--input-dir", default="/input", help="Input directory root")
    ap.add_argument("--out", default="/app/work/case_brief.json", help="Output JSON brief path")
    args = ap.parse_args(argv)

    brief = inspect_case(Path(args.case), Path(args.task), Path(args.input_dir))
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(brief, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(f"case_id={brief['case_id']}")
    print(f"output_contract={brief['output_contract']}")
    print(f"recommended_requirements_json={brief['recommended_requirements_json']}")
    print(f"recommended_plot_script={brief['recommended_plot_script']}")
    py_mods = brief["runtime_tools"]["python_modules"]
    cli_t = {k: bool(v) for k, v in brief["runtime_tools"]["cli_tools"].items()}
    print(f"python_modules={py_mods} | cli_tools={cli_t}")
    print(f"Wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
