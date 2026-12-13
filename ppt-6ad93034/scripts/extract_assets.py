#!/usr/bin/env python3
"""Step 2: Extract grounded research text, numeric facts, tables, and image assets
from /input (material.json, PDFs, CSV/JSON tables, and standalone figure files).
Never fabricates missing numbers or placeholder figures; explicitly logs gaps.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from common import (
    atomic_write_json,
    atomic_write_text,
    compact_text,
    ensure_dir,
    find_executable,
    has_python_pkg,
    read_json,
    read_text_safe,
)

CAPTION_RE = re.compile(
    r"^(?:Fig(?:ure|\.)?|Table|图|表)\s*[0-9A-Za-z\-]+[:.：\s].+",
    re.IGNORECASE,
)
METRIC_RE = re.compile(
    r"(?:±|\+/-|\d+(?:\.\d+)?\s*(?:%|ms|s|Hz|kHz|MHz|GHz|nm|μm|um|mm|cm|m|K|°C|eV|meV|MPa|GPa|kJ|mol|wt%|vol%|mAh|W|mW|dB|x|×))",
    re.IGNORECASE,
)


def inspect_image_file(img_path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "path": img_path.as_posix(),
        "filename": img_path.name,
        "ext": img_path.suffix.lower().lstrip("."),
        "size_bytes": img_path.stat().st_size if img_path.exists() else 0,
        "width_px": None,
        "height_px": None,
        "aspect_ratio": None,
        "is_bitmap_only_no_raw_table": True,
        "status": "ok",
    }
    if info["ext"] == "svg":
        info["is_bitmap_only_no_raw_table"] = False
        info["status"] = "vector_svg"
        return info
    if has_python_pkg("PIL"):
        try:
            from PIL import Image

            with Image.open(img_path) as im:
                w, h = im.size
                info["width_px"] = w
                info["height_px"] = h
                info["aspect_ratio"] = round(w / h, 4) if h else None
                info["mode"] = im.mode
                if w < 200 or h < 120:
                    info["low_resolution_warning"] = f"Low resolution image ({w}x{h}px); avoid upscaling."
        except Exception as exc:
            info["status"] = "unreadable_image"
            info["error"] = str(exc)
    return info


def extract_from_material_json(mat_path: Path) -> dict[str, Any]:
    raw = read_json(mat_path)
    sections: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    figures: list[dict[str, Any]] = []
    key_facts: list[dict[str, Any]] = []
    warnings: list[str] = []

    if not isinstance(raw, dict):
        return {
            "sections": [{"source_id": "MAT_RAW", "heading": "material.json", "text": compact_text(str(raw), 1500)}],
            "tables": [],
            "figures": [],
            "key_facts": [],
            "warnings": [],
        }

    # Capture top-level textual sections
    sec_idx = 0
    for key in ("title", "abstract", "summary", "problem", "motivation", "method", "methods", "results", "discussion", "limitations", "conclusion"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            sec_idx += 1
            sections.append(
                {
                    "source_id": f"MAT_S{sec_idx:02d}",
                    "origin": f"material.json:{key}",
                    "heading": key,
                    "text": val.strip(),
                }
            )
            if METRIC_RE.search(val):
                key_facts.append(
                    {
                        "source_id": f"MAT_S{sec_idx:02d}",
                        "origin": f"material.json:{key}",
                        "excerpt": compact_text(val, 260),
                    }
                )

    raw_sections = raw.get("sections")
    if isinstance(raw_sections, list):
        for i, item in enumerate(raw_sections, start=1):
            if isinstance(item, dict):
                sid = str(item.get("id") or f"SEC_{i:02d}")
                heading = str(item.get("heading") or item.get("title") or f"Section {i}")
                body = str(item.get("content") or item.get("text") or item.get("summary") or "").strip()
                if body:
                    sections.append(
                        {
                            "source_id": sid,
                            "origin": f"material.json:sections[{i - 1}]",
                            "heading": heading,
                            "text": body,
                        }
                    )
                    for sent in re.split(r"(?<=[。！？.!?])\s+", body):
                        if METRIC_RE.search(sent):
                            key_facts.append(
                                {
                                    "source_id": sid,
                                    "origin": f"material.json:{heading}",
                                    "excerpt": compact_text(sent, 240),
                                }
                            )

    raw_tables = raw.get("tables")
    if isinstance(raw_tables, list):
        for i, tbl in enumerate(raw_tables, start=1):
            if isinstance(tbl, dict):
                tid = str(tbl.get("id") or tbl.get("table_id") or f"TBL_{i:02d}")
                tables.append(
                    {
                        "table_id": tid,
                        "origin": f"material.json:tables[{i - 1}]",
                        "caption": str(tbl.get("caption") or tbl.get("title") or ""),
                        "headers": tbl.get("headers") or tbl.get("columns") or [],
                        "rows": tbl.get("rows") or tbl.get("data") or [],
                    }
                )

    raw_figs = raw.get("figures")
    if isinstance(raw_figs, list):
        for i, fig in enumerate(raw_figs, start=1):
            if isinstance(fig, dict):
                fid = str(fig.get("id") or fig.get("figure_id") or f"FIG_{i:02d}")
                fpath = fig.get("path") or fig.get("file") or ""
                entry = {
                    "figure_id": fid,
                    "origin": f"material.json:figures[{i - 1}]",
                    "caption": str(fig.get("caption") or fig.get("title") or ""),
                    "declared_path": str(fpath),
                    "has_raw_data": bool(fig.get("data") or fig.get("raw_data")),
                    "status": "declared_in_material",
                }
                if not fpath:
                    entry["status"] = "missing_image_path"
                    warnings.append(f"Figure {fid} in material.json has no image path; do not fabricate a placeholder chart.")
                figures.append(entry)

    # Also capture any remaining top-level list/dict fields gracefully
    known_keys = {
        "title", "abstract", "summary", "problem", "motivation", "method", "methods",
        "results", "discussion", "limitations", "conclusion", "sections", "tables", "figures",
    }
    for k, v in raw.items():
        if k in known_keys:
            continue
        if isinstance(v, (str, list, dict)) and v:
            txt = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            if len(txt) > 12:
                sec_idx += 1
                sections.append(
                    {
                        "source_id": f"MAT_EXTRA_{sec_idx:02d}",
                        "origin": f"material.json:{k}",
                        "heading": k,
                        "text": txt[:2500],
                    }
                )

    return {
        "sections": sections,
        "tables": tables,
        "figures": figures,
        "key_facts": key_facts[:80],
        "warnings": warnings,
    }


def extract_from_pdf(pdf_path: Path, fig_out_dir: Path) -> dict[str, Any]:
    sections: list[dict[str, Any]] = []
    figures: list[dict[str, Any]] = []
    captions: list[dict[str, Any]] = []
    key_facts: list[dict[str, Any]] = []
    warnings: list[str] = []

    if has_python_pkg("pymupdf") or has_python_pkg("fitz"):
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz

        doc = fitz.open(str(pdf_path))
        seen_xrefs: set[int] = set()
        fig_counter = 0
        for pno in range(len(doc)):
            page = doc[pno]
            text = page.get_text("text").strip()
            pid = f"{pdf_path.stem}_p{pno + 1:02d}"
            if text:
                sections.append(
                    {
                        "source_id": pid,
                        "origin": f"{pdf_path.name}:page_{pno + 1}",
                        "heading": f"{pdf_path.name} Page {pno + 1}",
                        "page": pno + 1,
                        "text": text[:6000],
                    }
                )
                for line in text.splitlines():
                    ln = line.strip()
                    if CAPTION_RE.match(ln):
                        captions.append(
                            {"source_id": pid, "page": pno + 1, "caption": compact_text(ln, 280)}
                        )
                    elif METRIC_RE.search(ln) and len(ln) >= 16:
                        key_facts.append(
                            {"source_id": pid, "origin": f"{pdf_path.name}:p{pno + 1}", "excerpt": compact_text(ln, 240)}
                        )
            else:
                warnings.append(f"{pdf_path.name} page {pno + 1} yielded empty text layer (possible scanned page).")

            # Extract embedded raster images above reasonable thumbnail size
            for img_tuple in page.get_images(full=True):
                xref = img_tuple[0]
                if xref in seen_xrefs:
                    continue
                seen_xrefs.add(xref)
                try:
                    base = doc.extract_image(xref)
                    w = int(base.get("width", 0))
                    h = int(base.get("height", 0))
                    if w < 120 or h < 80:
                        continue
                    fig_counter += 1
                    ext = base.get("ext", "png")
                    out_file = fig_out_dir / f"{pdf_path.stem}_p{pno + 1:02d}_img{fig_counter:02d}.{ext}"
                    out_file.write_bytes(base["image"])
                    meta = inspect_image_file(out_file)
                    meta.update(
                        {
                            "figure_id": f"PDF_FIG_{fig_counter:02d}",
                            "origin": f"{pdf_path.name}:page_{pno + 1}:xref_{xref}",
                            "page": pno + 1,
                        }
                    )
                    figures.append(meta)
                except Exception as exc:
                    warnings.append(f"Could not extract image xref {xref} on {pdf_path.name} p{pno + 1}: {exc}")
        doc.close()
    else:
        pdftotext = find_executable(["pdftotext"])
        if pdftotext:
            proc = subprocess.run(
                [pdftotext, str(pdf_path), "-"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                pages = proc.stdout.split("\x0c")
                for pno, ptxt in enumerate(pages, start=1):
                    ptxt = ptxt.strip()
                    if not ptxt:
                        continue
                    sections.append(
                        {
                            "source_id": f"{pdf_path.stem}_p{pno:02d}",
                            "origin": f"{pdf_path.name}:page_{pno}",
                            "heading": f"{pdf_path.name} Page {pno}",
                            "page": pno,
                            "text": ptxt[:6000],
                        }
                    )
            else:
                warnings.append(f"pdftotext failed on {pdf_path.name}: {proc.stderr[:200]}")
        else:
            warnings.append(f"Neither PyMuPDF (fitz) nor pdftotext available to parse {pdf_path.name}.")

    return {
        "sections": sections,
        "figures": figures,
        "captions": captions,
        "key_facts": key_facts[:80],
        "warnings": warnings,
    }


def extract_csv_table(csv_path: Path, idx: int) -> dict[str, Any]:
    delim = "\t" if csv_path.suffix.lower() == ".tsv" else ","
    rows: list[list[str]] = []
    with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.reader(fh, delimiter=delim)
        for row in reader:
            if any(cell.strip() for cell in row):
                rows.append([c.strip() for c in row])
    headers = rows[0] if rows else []
    body = rows[1:61] if len(rows) > 1 else []
    return {
        "table_id": f"DATA_TBL_{idx:02d}",
        "origin": csv_path.name,
        "caption": csv_path.stem,
        "headers": headers,
        "rows": body,
        "total_data_rows": max(0, len(rows) - 1),
    }


def render_evidence_brief_md(index: dict[str, Any]) -> str:
    lines: list[str] = [
        "# Evidence & Asset Brief",
        "",
        f"- **Sections**: {len(index['sections'])}",
        f"- **Tables**: {len(index['tables'])}",
        f"- **Figures**: {len(index['figures'])}",
        f"- **Key numeric facts**: {len(index['key_facts'])}",
        f"- **Warnings/Exceptions**: {len(index['warnings'])}",
        "",
        "## Sections",
    ]
    for sec in index["sections"]:
        lines.append(
            f"- `{sec['source_id']}` ({sec.get('origin')}): **{sec.get('heading')}** — "
            f"{compact_text(sec.get('text', ''), 220)}"
        )

    if index["tables"]:
        lines.extend(["", "## Tables"])
        for tbl in index["tables"]:
            hdr = " | ".join(str(h) for h in tbl.get("headers", [])[:8])
            lines.append(
                f"- `{tbl['table_id']}` ({tbl.get('origin')}): {tbl.get('caption') or '(no caption)'} "
                f"| cols=[{hdr}] | rows={len(tbl.get('rows', []))}"
            )

    if index["figures"]:
        lines.extend(["", "## Figures"])
        for fig in index["figures"]:
            dims = f"{fig.get('width_px')}x{fig.get('height_px')} ar={fig.get('aspect_ratio')}" if fig.get("width_px") else "no_dims"
            lines.append(
                f"- `{fig.get('figure_id')}` ({fig.get('status')}): path=`{fig.get('path') or fig.get('declared_path')}` "
                f"| {dims} | bitmap_only={fig.get('is_bitmap_only_no_raw_table')} | caption={compact_text(fig.get('caption', ''), 120)}"
            )

    if index["captions"]:
        lines.extend(["", "## Detected Figure/Table Captions in PDFs"])
        for cap in index["captions"][:30]:
            lines.append(f"- `{cap['source_id']}` p.{cap['page']}: {cap['caption']}")

    if index["warnings"]:
        lines.extend(["", "## Asset Warnings & Exceptions"])
        for w in index["warnings"]:
            lines.append(f"- {w}")

    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract grounded research text, tables, and figures from /input.")
    parser.add_argument("--input-dir", default="/input", help="Input directory.")
    parser.add_argument("--work-dir", default="/app/work", help="Working directory.")
    parser.add_argument("--out", default=None, help="Output JSON path (default: <work-dir>/evidence_index.json).")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    work_dir = ensure_dir(Path(args.work_dir))
    fig_out_dir = ensure_dir(work_dir / "extracted_figures")
    out_json = Path(args.out) if args.out else work_dir / "evidence_index.json"
    out_md = out_json.parent / "evidence_brief.md"

    sections: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    figures: list[dict[str, Any]] = []
    captions: list[dict[str, Any]] = []
    key_facts: list[dict[str, Any]] = []
    warnings: list[str] = []

    mat_path = input_dir / "material.json"
    if mat_path.exists():
        res = extract_from_material_json(mat_path)
        sections.extend(res["sections"])
        tables.extend(res["tables"])
        figures.extend(res["figures"])
        key_facts.extend(res["key_facts"])
        warnings.extend(res["warnings"])

    img_exts = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".svg"}
    tbl_counter = 0
    standalone_fig_counter = 0

    for p in sorted(input_dir.rglob("*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        rel = p.relative_to(input_dir).as_posix()

        if ext == ".pdf":
            res = extract_from_pdf(p, fig_out_dir)
            sections.extend(res["sections"])
            figures.extend(res["figures"])
            captions.extend(res["captions"])
            key_facts.extend(res["key_facts"])
            warnings.extend(res["warnings"])
        elif ext in img_exts:
            standalone_fig_counter += 1
            meta = inspect_image_file(p)
            meta["figure_id"] = f"INPUT_FIG_{standalone_fig_counter:02d}"
            meta["origin"] = rel
            if meta.get("low_resolution_warning"):
                warnings.append(f"{rel}: {meta['low_resolution_warning']}")
            if meta.get("status") == "unreadable_image":
                warnings.append(f"{rel}: unreadable image ({meta.get('error')})")
            figures.append(meta)
        elif ext in (".csv", ".tsv"):
            tbl_counter += 1
            try:
                tables.append(extract_csv_table(p, tbl_counter))
            except Exception as exc:
                warnings.append(f"Failed to parse tabular file {rel}: {exc}")
        elif ext in (".md", ".txt") and p.name.lower() != "task.md":
            txt = read_text_safe(p, max_chars=8000).strip()
            if txt:
                sections.append(
                    {
                        "source_id": f"DOC_{p.stem}",
                        "origin": rel,
                        "heading": p.name,
                        "text": txt,
                    }
                )

    # Cross-resolve figures declared in material.json against actual image files
    for fig in figures:
        if fig.get("status") == "declared_in_material" and fig.get("declared_path"):
            cand = Path(fig["declared_path"])
            if not cand.exists():
                for base in (input_dir, input_dir / "artifacts", input_dir / "figures"):
                    test_p = (base / fig["declared_path"]).resolve()
                    if test_p.exists():
                        cand = test_p
                        break
            if cand.exists():
                meta = inspect_image_file(cand)
                fig.update(meta)
                if fig.get("has_raw_data"):
                    fig["is_bitmap_only_no_raw_table"] = False
            else:
                fig["status"] = "missing_file"
                warnings.append(
                    f"Declared figure {fig.get('figure_id')} path '{fig.get('declared_path')}' not found on disk; do not fabricate it."
                )

    index = {
        "input_dir": input_dir.as_posix(),
        "extracted_figures_dir": fig_out_dir.as_posix(),
        "sections": sections,
        "tables": tables,
        "figures": figures,
        "captions": captions,
        "key_facts": key_facts[:120],
        "warnings": warnings,
    }

    atomic_write_json(out_json, index)
    atomic_write_text(out_md, render_evidence_brief_md(index))

    print(
        f"[extract_assets] sections={len(sections)} tables={len(tables)} "
        f"figures={len(figures)} facts={len(key_facts)} warnings={len(warnings)} "
        f"out={out_json.as_posix()}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
