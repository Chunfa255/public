#!/usr/bin/env python3
"""Step 4: Export PPTX -> PDF via LibreOffice, render per-slide PNG previews, and inspect PDF font fidelity."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}


def extract_pptx_declared_fonts(pptx_path: Path) -> list[str]:
    """Scan slide XML and theme XML inside PPTX to list declared non-placeholder font typefaces."""
    fonts: set[str] = set()
    try:
        with zipfile.ZipFile(pptx_path, "r") as zf:
            for name in zf.namelist():
                if not name.endswith(".xml"):
                    continue
                if not (name.startswith("ppt/slides/") or name.startswith("ppt/theme/") or name.startswith("ppt/slideMasters/")):
                    continue
                try:
                    root = ET.fromstring(zf.read(name))
                except Exception:
                    continue
                for tag in ("a:latin", "a:ea", "a:cs"):
                    for node in root.findall(f".//{tag}", NS):
                        tf = (node.attrib.get("typeface") or "").strip()
                        if tf and not tf.startswith("+"):
                            fonts.add(tf)
    except Exception:
        pass
    return sorted(fonts)


def get_pptx_slide_count(pptx_path: Path) -> int:
    try:
        from pptx import Presentation  # type: ignore

        return len(Presentation(str(pptx_path)).slides)
    except Exception:
        return 0


def extract_pdf_fonts(pdf_path: Path) -> dict[str, Any]:
    """Extract actual PDF fonts via pymupdf (and pdffonts if available)."""
    fonts: set[str] = set()
    embedded_count = 0
    total_refs = 0
    page_count = 0

    try:
        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
            import fitz  # type: ignore

        doc = fitz.open(str(pdf_path))
        page_count = len(doc)
        for p in doc:
            for f in p.get_fonts(full=True):
                # f = (xref, ext, type, basefont, name, encoding, referencer)
                base = str(f[3] or "")
                # Strip subset prefix like ABCDEF+FontName
                clean = re.sub(r"^[A-Z]{6}\+", "", base).strip()
                if clean:
                    fonts.add(clean)
                    total_refs += 1
                    if f[1]:
                        embedded_count += 1
        doc.close()
    except Exception:
        pass

    pdffonts_bin = shutil.which("pdffonts")
    if not fonts and pdffonts_bin:
        proc = subprocess.run([pdffonts_bin, str(pdf_path)], capture_output=True, text=True, check=False)
        for line in proc.stdout.splitlines()[2:]:
            cols = line.split()
            if cols:
                clean = re.sub(r"^[A-Z]{6}\+", "", cols[0]).strip()
                if clean:
                    fonts.add(clean)

    return {
        "pdf_page_count": page_count,
        "pdf_actual_fonts": sorted(fonts),
        "embedded_font_refs": embedded_count,
        "total_font_refs": total_refs,
    }


def detect_font_substitutions(declared: list[str], actual_pdf: list[str]) -> list[dict[str, Any]]:
    """Flag declared PPTX fonts that do not appear in the exported PDF font table."""
    if not actual_pdf:
        return []
    actual_norm = [re.sub(r"[\s\-_,]+", "", f).lower() for f in actual_pdf]
    subs: list[dict[str, Any]] = []
    for dec in declared:
        dn = re.sub(r"[\s\-_,]+", "", dec).lower()
        if not dn:
            continue
        matched = any(dn in an or an in dn for an in actual_norm)
        if not matched:
            subs.append(
                {
                    "declared_font": dec,
                    "status": "not_found_in_pdf",
                    "pdf_fonts_present": actual_pdf[:10],
                }
            )
    return subs


def render_pdf_to_pngs(pdf_path: Path, previews_dir: Path, dpi: int) -> tuple[list[str], str]:
    previews_dir.mkdir(parents=True, exist_ok=True)
    # Remove stale slide_*.png
    for old in previews_dir.glob("slide_*.png"):
        try:
            old.unlink()
        except Exception:
            pass

    try:
        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
            import fitz  # type: ignore

        doc = fitz.open(str(pdf_path))
        paths: list[str] = []
        for idx, page in enumerate(doc, 1):
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            out_png = previews_dir / f"slide_{idx:02d}.png"
            pix.save(str(out_png))
            paths.append(str(out_png))
        doc.close()
        return paths, "pymupdf"
    except Exception as exc:
        pdftoppm = shutil.which("pdftoppm")
        if not pdftoppm:
            return [], f"failed ({exc})"
        prefix = previews_dir / "slide"
        proc = subprocess.run([pdftoppm, "-png", "-r", str(dpi), str(pdf_path), str(prefix)], capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            return [], f"pdftoppm_failed ({proc.stderr.strip()[:200]})"
        produced = sorted(previews_dir.glob("slide-*.png"))
        paths = []
        for idx, p in enumerate(produced, 1):
            target = previews_dir / f"slide_{idx:02d}.png"
            p.replace(target)
            paths.append(str(target))
        return paths, "pdftoppm"


def main() -> None:
    parser = argparse.ArgumentParser(description="Export PPTX to PDF & PNG previews and check font fidelity.")
    parser.add_argument("--pptx", required=True, help="Input .pptx path")
    parser.add_argument("--pdf", required=True, help="Output .pdf path")
    parser.add_argument("--previews-dir", required=True, help="Output directory for slide_XX.png previews")
    parser.add_argument("--report", default="/app/work/render_report.json", help="Output render_report.json path")
    parser.add_argument("--dpi", type=int, default=150, help="PNG preview DPI (default: 150)")
    args = parser.parse_args()

    pptx_path = Path(args.pptx).resolve()
    pdf_path = Path(args.pdf).resolve()
    previews_dir = Path(args.previews_dir).resolve()
    report_path = Path(args.report)

    declared_fonts = extract_pptx_declared_fonts(pptx_path)
    pptx_slides = get_pptx_slide_count(pptx_path)
    soffice_bin = shutil.which("soffice") or shutil.which("libreoffice")

    report: dict[str, Any] = {
        "pptx_path": str(pptx_path),
        "pdf_path": str(pdf_path),
        "previews_dir": str(previews_dir),
        "pptx_slide_count": pptx_slides,
        "pptx_declared_fonts": declared_fonts,
        "soffice_bin": soffice_bin,
        "soffice_version": None,
        "render_status": "not_started",
        "pdf_page_count": 0,
        "page_count_match": False,
        "pdf_actual_fonts": [],
        "font_substitutions": [],
        "preview_pngs": [],
        "png_backend": None,
        "errors": [],
    }

    if not pptx_path.is_file():
        report["render_status"] = "failed_missing_pptx"
        report["errors"].append(f"PPTX not found: {pptx_path}")
    elif not soffice_bin:
        report["render_status"] = "skipped_missing_soffice"
        report["errors"].append("LibreOffice (soffice) not found in PATH; PDF/PNG export skipped honestly.")
    else:
        try:
            ver_proc = subprocess.run([soffice_bin, "--version"], capture_output=True, text=True, timeout=15, check=False)
            report["soffice_version"] = (ver_proc.stdout or ver_proc.stderr).strip()
        except Exception:
            pass

        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="lo_profile_") as tmp_prof, tempfile.TemporaryDirectory(prefix="lo_out_") as tmp_out:
            profile_uri = Path(tmp_prof).resolve().as_uri()
            cmd = [
                soffice_bin,
                f"-env:UserInstallation={profile_uri}",
                "--headless",
                "--nologo",
                "--nodefault",
                "--nofirststartwizard",
                "--convert-to",
                "pdf",
                "--outdir",
                tmp_out,
                str(pptx_path),
            ]
            env = os.environ.copy()
            env.setdefault("HOME", tmp_prof)
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, env=env, check=False)
                expected_pdf = Path(tmp_out) / f"{pptx_path.stem}.pdf"
                if proc.returncode == 0 and expected_pdf.is_file():
                    shutil.copy2(expected_pdf, pdf_path)
                    font_info = extract_pdf_fonts(pdf_path)
                    report["pdf_page_count"] = font_info["pdf_page_count"]
                    report["pdf_actual_fonts"] = font_info["pdf_actual_fonts"]
                    report["page_count_match"] = (font_info["pdf_page_count"] == pptx_slides)
                    report["font_substitutions"] = detect_font_substitutions(declared_fonts, font_info["pdf_actual_fonts"])

                    pngs, png_backend = render_pdf_to_pngs(pdf_path, previews_dir, dpi=args.dpi)
                    report["preview_pngs"] = pngs
                    report["png_backend"] = png_backend
                    report["render_status"] = "completed" if pngs else "pdf_only_png_failed"
                else:
                    report["render_status"] = "failed_soffice_convert"
                    report["errors"].append(f"soffice rc={proc.returncode}: {(proc.stderr or proc.stdout).strip()[:400]}")
            except subprocess.TimeoutExpired:
                report["render_status"] = "failed_soffice_timeout"
                report["errors"].append("soffice --convert-to pdf timed out after 180s.")
            except Exception as exc:
                report["render_status"] = "failed_exception"
                report["errors"].append(str(exc))

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"[render_deck] status={report['render_status']} "
        f"slides={pptx_slides} pdf_pages={report['pdf_page_count']} "
        f"pngs={len(report['preview_pngs'])} font_subs={len(report['font_substitutions'])}"
    )
    if report["font_substitutions"]:
        print("  font_substitutions:", [s["declared_font"] for s in report["font_substitutions"][:6]])
    if report["errors"]:
        print("  errors:", report["errors"])


if __name__ == "__main__":
    main()
