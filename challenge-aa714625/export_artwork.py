#!/usr/bin/env python3
"""Standardized scientific artwork exporter and real-file preflight checker.

Usage:
    python3 export_artwork.py <requirements.json> <plot_script.py> <output_dir>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

# Ensure sibling scripts/ package is importable regardless of current working directory
_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

from scripts.figure_export import export_figure_by_spec
from scripts.preflight_inspect import _find_tool, run_preflight
from scripts.spec_utils import load_and_normalize_spec


def _render_preview_png(artwork_path: Path, fmt: str, preview_path: Path) -> Optional[str]:
    """Render exported TIFF/PDF/EPS into a PNG preview outside final deliverables if requested."""
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "TIFF":
        from PIL import Image

        with Image.open(artwork_path) as img:
            img.convert("RGB").save(preview_path, format="PNG")
        return str(preview_path)
    if fmt == "PDF":
        try:
            import pymupdf as fitz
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

    preview_written = None
    if args.preview:
        preview_written = _render_preview_png(artwork_path, spec["format"], Path(args.preview).resolve())

    # Concise stdout summary for agent/CLI consumption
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
