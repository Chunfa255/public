#!/usr/bin/env python3
"""Standardized scientific artwork exporter and real-file preflight checker.

Usage:
    python3 export_artwork.py <requirements.json> <plot_script.py> <output_dir>
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

sys.dont_write_bytecode = True


def _resolve_skill_root() -> Path:
    """Locate sibling scripts/ directory even if export_artwork.py was copied standalone."""
    this_dir = Path(__file__).resolve().parent
    candidates = [this_dir]
    env_dir = os.environ.get("SKILL_DIR")
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.append(Path("/skills/weekly-skill"))
    for cand in candidates:
        if (cand / "scripts" / "figure_export.py").is_file():
            return cand
    return this_dir


def _load_sibling_module(skill_root: Path, mod_name: str):
    """Load module from <skill_root>/scripts without colliding with unrelated 'scripts' packages."""
    scripts_dir = skill_root / "scripts"
    pkg_key = "_sci_artwork_export_scripts"
    if pkg_key not in sys.modules:
        pkg_spec = importlib.util.spec_from_file_location(
            pkg_key,
            str(scripts_dir / "__init__.py"),
            submodule_search_locations=[str(scripts_dir)],
        )
        if pkg_spec is None or pkg_spec.loader is None:
            raise ImportError(f"Cannot locate scripts package under {scripts_dir}")
        pkg = importlib.util.module_from_spec(pkg_spec)
        sys.modules[pkg_key] = pkg
        pkg_spec.loader.exec_module(pkg)

    full_name = f"{pkg_key}.{mod_name}"
    if full_name in sys.modules:
        return sys.modules[full_name]
    mod_path = scripts_dir / f"{mod_name}.py"
    spec = importlib.util.spec_from_file_location(full_name, str(mod_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {mod_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = mod
    spec.loader.exec_module(mod)
    return mod


_SKILL_ROOT = _resolve_skill_root()
_spec_utils = _load_sibling_module(_SKILL_ROOT, "spec_utils")
_figure_export = _load_sibling_module(_SKILL_ROOT, "figure_export")
_preflight_inspect = _load_sibling_module(_SKILL_ROOT, "preflight_inspect")
_audit_output = _load_sibling_module(_SKILL_ROOT, "audit_output")

load_and_normalize_spec = _spec_utils.load_and_normalize_spec
export_figure_by_spec = _figure_export.export_figure_by_spec
run_preflight = _preflight_inspect.run_preflight
_find_tool = _preflight_inspect._find_tool


def _render_preview_png(artwork_path: Path, fmt: str, preview_path: Path) -> Optional[str]:
    """Render exported TIFF/PDF/EPS into a PNG preview outside final deliverables if requested."""
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "TIFF":
        from PIL import Image

        with Image.open(artwork_path) as img:
            img.convert("RGB").save(preview_path, format="PNG")
        return str(preview_path)
    if fmt == "PDF":
        fitz = None
        try:
            import pymupdf as fitz  # type: ignore
        except Exception:
            try:
                import fitz  # type: ignore
            except Exception:
                fitz = None
        if fitz is not None:
            doc = fitz.open(str(artwork_path))
            try:
                pix = doc[0].get_pixmap(dpi=150, alpha=False)
                pix.save(str(preview_path))
                return str(preview_path)
            finally:
                doc.close()
        pdftoppm_bin = _find_tool(("pdftoppm",))
        if pdftoppm_bin:
            import subprocess

            prefix = preview_path.with_suffix("")
            proc = subprocess.run(
                [pdftoppm_bin, "-png", "-r", "150", "-singlefile", str(artwork_path), str(prefix)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if proc.returncode == 0 and preview_path.is_file():
                return str(preview_path)
    if fmt == "EPS":
        import subprocess

        gs_bin = _find_tool(("gs", "gswin64c", "gswin32c"))
        if gs_bin:
            proc = subprocess.run(
                [
                    gs_bin,
                    "-dBATCH",
                    "-dNOPAUSE",
                    "-dQUIET",
                    "-dEPSCrop",
                    "-sDEVICE=png16m",
                    "-r150",
                    f"-sOutputFile={preview_path}",
                    str(artwork_path),
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if proc.returncode == 0 and preview_path.is_file():
                return str(preview_path)
    return None


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export a matplotlib make_figure() artwork per JSON spec and run real-file preflight checks."
    )
    parser.add_argument("requirements_json", help="Path to technical requirements JSON file.")
    parser.add_argument("plot_script", help="Path to Python script defining make_figure().")
    parser.add_argument("output_dir", help="Directory where exported artwork and preflight.json will be written.")
    parser.add_argument(
        "--preview",
        default=None,
        help="Optional path to save a PNG visual inspection preview (keep outside final output_dir when submitting).",
    )
    parser.add_argument(
        "--case",
        default=None,
        help="Optional path to /input/case.json; when combined with --write-result, writes contract-compliant result.json.",
    )
    parser.add_argument(
        "--write-result",
        action="store_true",
        help="Also emit <output_dir>/result.json aligned with preflight.json and optional --case contract.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit with code 2 when preflight.json all_pass is false (default: advisory exit 0).",
    )
    args = parser.parse_args(argv)

    spec_path = Path(args.requirements_json).resolve()
    script_path = Path(args.plot_script).resolve()
    out_dir = Path(args.output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    spec = load_and_normalize_spec(spec_path)
    export_telemetry = export_figure_by_spec(spec, script_path, out_dir)
    artwork_path = Path(export_telemetry["output_path"])

    preflight: Dict[str, Any] = run_preflight(artwork_path, spec, export_telemetry)
    preflight_path = out_dir / "preflight.json"
    preflight_path.write_text(json.dumps(preflight, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if args.write_result:
        case_path = Path(args.case).resolve() if args.case else Path("/input/case.json")
        case_json = _audit_output._load_json(case_path)
        dep_script = out_dir / "export_artwork.py"
        res_payload = _audit_output.build_result_payload(
            case_json, preflight, out_dir, dep_script if dep_script.is_file() else None
        )
        (out_dir / "result.json").write_text(
            json.dumps(res_payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    preview_written = None
    if args.preview:
        preview_written = _render_preview_png(artwork_path, spec["format"], Path(args.preview).resolve())

    summary = preflight.get("summary", {})
    print(f"Exported: {artwork_path}")
    print(f"Preflight: {preflight_path}")
    print(
        f"Status: all_pass={preflight.get('all_pass')} "
        f"({summary.get('passed_checks', 0)}/{summary.get('total_checks', 0)} checks passed)"
    )
    failed = summary.get("failed_checks") or []
    if failed:
        print("Failed checks:")
        for key in failed:
            item = preflight["checks"].get(key, {})
            print(f"  - {key}: required={item.get('required')} | measured={item.get('measured')} | {item.get('notes')}")
    if preview_written:
        print(f"Preview PNG: {preview_written}")

    if args.strict and not preflight.get("all_pass"):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
