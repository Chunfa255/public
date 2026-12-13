#!/usr/bin/env python3
"""Deterministic scientific paper extractor with reading-order blocks, figure/table/equation registries, and figure crops."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

FIG_CAPTION_RE = re.compile(
    r"^\s*(?:Fig(?:ure)?\.?|图)\s*(\d+[A-Za-z]?)\s*[:.：\-–—]?\s*(.+)$",
    re.I,
)
TBL_CAPTION_RE = re.compile(
    r"^\s*(?:Table|Tab\.?|表)\s*(\d+[A-Za-z]?)\s*[:.：\-–—]?\s*(.+)$",
    re.I,
)
SECTION_RE = re.compile(
    r"^(?:(\d+(?:\.\d+)*|[IVX]+)\.?\s+[A-Z\u4e00-\u9fff].{1,90}|"
    r"(?:Abstract|Introduction|Background|Related Work|Methods?|Methodology|Materials and Methods|"
    r"Experimental(?: Setup)?|Results?(?: and Discussion)?|Discussion|Limitations?|Conclusion(?:s)?|References|"
    r"摘要|引言|方法|实验|结果|讨论|局限性?|结论|参考文献))\s*$",
    re.I,
)
NUMERIC_FACT_RE = re.compile(
    r"(?:\b\d+(?:\.\d+)?\s*(?:%|±|\+/-|ms|s|min|h|Hz|kHz|MHz|GHz|nm|μm|um|mm|cm|m|K|°C|eV|meV|"
    r"kJ/mol|kcal/mol|MPa|GPa|Pa|bar|atm|mg|g|kg|mL|L|mol|M|mM|μM|dB|W|mW|V|mV|A|mA|×|x|fold)\b|"
    r"\bp\s*[<≤=]\s*0?\.\d+\b|\b(?:R2|R\^2|AUC|F1|BLEU|RMSE|MAE|MSE|FID|PSNR|SSIM)\s*[=:]\s*\d+(?:\.\d+)?)",
    re.I,
)
EQ_NUM_RE = re.compile(r"\((\d+(?:\.\d+)?)\)\s*$")

SCHEMATIC_HINTS = (
    "schematic", "overview", "architecture", "framework", "pipeline", "workflow",
    "illustration", "diagram", "concept", "mechanism", "setup", "apparatus",
    "示意图", "架构", "框架", "流程", "原理图", "装置",
)
DATA_PLOT_HINTS = (
    "accuracy", "performance", "comparison", "ablation", "curve", "plot", "distribution",
    "measured", "experimental", "error bar", "vs.", "versus", "spectrum", "spectra",
    "yield", "efficiency", "loss", "latency", "throughput", "correlation", "regression",
    "实验", "曲线", "对比", "分布", "消融", "光谱", "准确率", "误差", "实测",
)


def classify_visual_kind(caption: str) -> str:
    low = caption.lower()
    s_score = sum(1 for k in SCHEMATIC_HINTS if k in low)
    d_score = sum(1 for k in DATA_PLOT_HINTS if k in low)
    if d_score > s_score and d_score > 0:
        return "experimental_data_plot"
    if s_score > d_score and s_score > 0:
        return "schematic_or_diagram"
    if s_score > 0 and d_score > 0:
        return "mixed_schematic_and_data"
    return "unclassified_figure"


def compute_garble_ratio(text: str) -> float:
    if not text:
        return 0.0
    bad = text.count("\ufffd") + len(re.findall(r"\(cid:\d+\)", text))
    return round(bad / max(len(text), 1), 4)


def clean_hyphenation(text: str) -> str:
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def sort_blocks_reading_order(blocks: list[dict[str, Any]], page_width: float) -> list[dict[str, Any]]:
    """Adaptive two-column band-aware XY-Cut reading order."""
    if not blocks:
        return []
    mid = page_width * 0.5
    full_width_thresh = page_width * 0.58

    # Separate spanning blocks from column blocks
    annotated = []
    for b in blocks:
        x0, y0, x1, y1 = b["bbox"]
        w = x1 - x0
        is_full = w >= full_width_thresh or (x0 < mid * 0.85 and x1 > mid * 1.15)
        col = 0 if is_full else (1 if (x0 + x1) / 2.0 < mid else 2)
        annotated.append((b, col, y0, y1, x0))

    # Check if page is actually multi-column (both col 1 and col 2 present)
    has_left = any(c == 1 for _, c, *_ in annotated)
    has_right = any(c == 2 for _, c, *_ in annotated)
    if not (has_left and has_right):
        return [b for b, *_ in sorted(annotated, key=lambda t: (round(t[2] / 6.0), t[4]))]

    # Partition vertically by full-width separator bands
    full_blocks = sorted([t for t in annotated if t[1] == 0], key=lambda t: t[2])
    col_blocks = [t for t in annotated if t[1] != 0]

    ordered: list[dict[str, Any]] = []
    y_cursor = -1e9
    for fb in full_blocks:
        fy0 = fb[2]
        band = [cb for cb in col_blocks if y_cursor <= cb[2] < fy0]
        left = sorted([cb for cb in band if cb[1] == 1], key=lambda t: (t[2], t[4]))
        right = sorted([cb for cb in band if cb[1] == 2], key=lambda t: (t[2], t[4]))
        ordered.extend([t[0] for t in left])
        ordered.extend([t[0] for t in right])
        ordered.append(fb[0])
        y_cursor = fy0

    tail = [cb for cb in col_blocks if cb[2] >= y_cursor]
    left = sorted([cb for cb in tail if cb[1] == 1], key=lambda t: (t[2], t[4]))
    right = sorted([cb for cb in tail if cb[1] == 2], key=lambda t: (t[2], t[4]))
    ordered.extend([t[0] for t in left])
    ordered.extend([t[0] for t in right])
    return ordered


def extract_figure_crops_pymupdf(
    doc: Any,
    figures: list[dict[str, Any]],
    fig_dir: Path,
    dpi: int = 200,
) -> list[dict[str, Any]]:
    """Extract real figure PNGs from PDF using embedded images or caption-anchored vector/page crops."""
    import pymupdf

    fig_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[dict[str, Any]] = []

    for fig in figures:
        pno = fig["page"] - 1
        page = doc[pno]
        rect = page.rect
        cx0, cy0, cx1, cy1 = fig["bbox"]
        fig_id_clean = re.sub(r"[^A-Za-z0-9_-]", "", str(fig["figure_id"]))
        out_png = fig_dir / f"fig_{fig_id_clean}_p{fig['page']:02d}.png"

        # Strategy 1: Find image/drawing bounding box directly above (or below) the caption
        img_rects: list[Any] = []
        for info in page.get_image_info(xrefs=True):
            b = info.get("bbox")
            if b:
                r = pymupdf.Rect(b)
                if r.width >= 50 and r.height >= 40:
                    img_rects.append(r)

        # Also check vector drawing cluster above caption
        draw_rects: list[Any] = []
        try:
            for d in page.get_drawings():
                r = d.get("rect")
                if r and r.width > 5 and r.height > 5:
                    draw_rects.append(r)
        except Exception:
            pass

        cap_rect = pymupdf.Rect(cx0, cy0, cx1, cy1)
        # Prefer regions above caption within same horizontal band (or full width)
        candidates = []
        for r in img_rects:
            if r.y1 <= cap_rect.y0 + 18 and (cap_rect.y0 - r.y1) < rect.height * 0.55:
                # Check horizontal overlap or wide figure
                horiz_overlap = min(r.x1, cap_rect.x1) - max(r.x0, cap_rect.x0)
                if horiz_overlap > 20 or r.width > rect.width * 0.45:
                    candidates.append(r)

        clip_rect = None
        method = "caption_region_crop"
        if candidates:
            union = candidates[0]
            for r in candidates[1:]:
                union = union | r
            clip_rect = pymupdf.Rect(
                max(rect.x0 + 8, union.x0 - 8),
                max(rect.y0 + 8, union.y0 - 8),
                min(rect.x1 - 8, union.x1 + 8),
                min(rect.y1 - 8, union.y1 + 8),
            )
            method = "embedded_image_cluster_crop"
        else:
            # Try vector drawings above caption
            vec_cands = [
                r for r in draw_rects
                if r.y1 <= cap_rect.y0 + 12 and r.y0 >= max(rect.y0 + 20, cap_rect.y0 - rect.height * 0.48)
                and (min(r.x1, cap_rect.x1 + 40) - max(r.x0, cap_rect.x0 - 40) > 15)
            ]
            if len(vec_cands) >= 3:
                union = vec_cands[0]
                for r in vec_cands[1:]:
                    union = union | r
                if union.width >= 80 and union.height >= 50:
                    clip_rect = pymupdf.Rect(
                        max(rect.x0 + 8, union.x0 - 12),
                        max(rect.y0 + 8, union.y0 - 12),
                        min(rect.x1 - 8, union.x1 + 12),
                        min(cap_rect.y0 - 2, union.y1 + 8),
                    )
                    method = "vector_drawing_cluster_crop"

        if clip_rect and clip_rect.width >= 60 and clip_rect.height >= 45:
            mat = pymupdf.Matrix(dpi / 72.0, dpi / 72.0)
            pix = page.get_pixmap(matrix=mat, clip=clip_rect, alpha=False)
            pix.save(str(out_png))
            fig["image_path"] = str(out_png)
            fig["image_width_px"] = pix.width
            fig["image_height_px"] = pix.height
            fig["aspect_ratio"] = round(pix.width / max(pix.height, 1), 3)
            fig["extraction_method"] = method
            extracted.append({
                "figure_id": fig["figure_id"],
                "page": fig["page"],
                "image_path": str(out_png),
                "width_px": pix.width,
                "height_px": pix.height,
                "aspect_ratio": fig["aspect_ratio"],
                "method": method,
            })
        else:
            fig["image_path"] = None
            fig["extraction_method"] = "unextracted_no_clear_visual_region"

    return extracted


def extract_pdf_pymupdf(pdf_path: Path, out_dir: Path, dpi: int = 200) -> dict[str, Any]:
    import pymupdf

    try:
        doc = pymupdf.open(str(pdf_path))
    except Exception as exc:
        return {"status": "failed", "error": f"corrupt_or_unreadable: {exc}", "pages": []}

    if doc.is_encrypted:
        return {"status": "failed", "error": "encrypted_requires_password", "pages": []}
    if len(doc) == 0:
        return {"status": "failed", "error": "empty_file", "pages": []}

    # First pass: collect raw blocks and detect repeating headers/footers
    raw_pages: list[dict[str, Any]] = []
    edge_line_counter: Counter[str] = Counter()
    for p_idx, page in enumerate(doc, start=1):
        pw, ph = page.rect.width, page.rect.height
        d = page.get_text("dict")
        blocks: list[dict[str, Any]] = []
        for blk in d.get("blocks", []):
            if blk.get("type") != 0:
                continue
            lines_txt = []
            max_font = 0.0
            for ln in blk.get("lines", []):
                spans_txt = []
                for sp in ln.get("spans", []):
                    t = sp.get("text", "")
                    if t:
                        spans_txt.append(t)
                        max_font = max(max_font, float(sp.get("size", 0.0)))
                joined = "".join(spans_txt).strip()
                if joined:
                    lines_txt.append(joined)
            txt = clean_hyphenation("\n".join(lines_txt))
            if not txt:
                continue
            bbox = [round(float(x), 1) for x in blk["bbox"]]
            if bbox[1] < ph * 0.08 or bbox[3] > ph * 0.92:
                norm = re.sub(r"\d+", "#", txt.splitlines()[0].strip())
                edge_line_counter[norm] += 1
            blocks.append({"text": txt, "bbox": bbox, "max_font_pt": round(max_font, 1)})
        raw_pages.append({"page": p_idx, "width": pw, "height": ph, "blocks": blocks, "image_count": len(page.get_images())})

    repeating_edges = {k for k, v in edge_line_counter.items() if len(doc) >= 3 and v >= max(2, int(len(doc) * 0.5))}

    pages_out: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    figures: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    equations: list[dict[str, Any]] = []
    numeric_facts: list[dict[str, Any]] = []
    ocr_recommended: list[int] = []
    uncertainty: list[dict[str, Any]] = []

    current_section = "Front Matter"

    for rp in raw_pages:
        pno = rp["page"]
        pw, ph = rp["width"], rp["height"]
        filtered = []
        for b in rp["blocks"]:
            first_line = b["text"].splitlines()[0].strip()
            norm = re.sub(r"\d+", "#", first_line)
            if (b["bbox"][1] < ph * 0.08 or b["bbox"][3] > ph * 0.92) and (
                norm in repeating_edges or re.fullmatch(r"\d{1,4}", first_line)
            ):
                continue
            filtered.append(b)

        ordered = sort_blocks_reading_order(filtered, pw)
        page_text_len = sum(len(b["text"]) for b in ordered)
        garble = compute_garble_ratio(" ".join(b["text"] for b in ordered))
        page_status = "text"
        if page_text_len < 40 and rp["image_count"] > 0:
            page_status = "scanned_or_image"
            ocr_recommended.append(pno)
        elif garble >= 0.05:
            page_status = "garbled_font_layer"
            ocr_recommended.append(pno)
        elif page_text_len == 0:
            page_status = "empty"

        page_blocks: list[dict[str, Any]] = []
        for b_idx, b in enumerate(ordered, start=1):
            bid = f"p{pno:02d}_b{b_idx:03d}"
            txt = b["text"]
            first_line = txt.splitlines()[0].strip()

            if len(first_line) <= 100 and SECTION_RE.match(first_line):
                current_section = first_line
                sections.append({"section": current_section, "page": pno, "block_id": bid})

            m_fig = FIG_CAPTION_RE.match(txt.replace("\n", " "))
            if m_fig:
                fid = f"Fig. {m_fig.group(1)}"
                cap = m_fig.group(0).strip()
                figures.append({
                    "figure_id": fid,
                    "figure_num": m_fig.group(1),
                    "page": pno,
                    "block_id": bid,
                    "bbox": b["bbox"],
                    "caption": cap[:500],
                    "visual_kind": classify_visual_kind(cap),
                })

            m_tbl = TBL_CAPTION_RE.match(txt.replace("\n", " "))
            if m_tbl:
                tid = f"Table {m_tbl.group(1)}"
                tables.append({
                    "table_id": tid,
                    "table_num": m_tbl.group(1),
                    "page": pno,
                    "block_id": bid,
                    "bbox": b["bbox"],
                    "caption": m_tbl.group(0).strip()[:500],
                    "rows": [],
                })

            if EQ_NUM_RE.search(txt) and len(txt) < 220 and any(ch in txt for ch in ("=", "∑", "∫", "+", "−", "/", "α", "β", "λ")):
                eq_m = EQ_NUM_RE.search(txt)
                equations.append({
                    "eq_id": f"Eq. ({eq_m.group(1)})" if eq_m else f"Eq_{bid}",
                    "page": pno,
                    "block_id": bid,
                    "text": txt[:240],
                })

            for sent in re.split(r"(?<=[.!?。！？])\s+", txt.replace("\n", " ")):
                sent = sent.strip()
                if 20 <= len(sent) <= 280 and NUMERIC_FACT_RE.search(sent):
                    numeric_facts.append({
                        "page": pno,
                        "block_id": bid,
                        "section": current_section,
                        "quote": sent,
                    })

            page_blocks.append({
                "block_id": bid,
                "section": current_section,
                "bbox": b["bbox"],
                "max_font_pt": b["max_font_pt"],
                "text": txt,
            })

        # Extract native structured tables on this page via PyMuPDF find_tables if available
        try:
            import contextlib
            import io
            page_obj = doc[pno - 1]
            if hasattr(page_obj, "find_tables"):
                with contextlib.redirect_stdout(io.StringIO()):
                    found_tbls = page_obj.find_tables()
                for t_idx, ft in enumerate(found_tbls.tables, start=1):
                    rows = ft.extract()
                    if not rows or len(rows) < 2:
                        continue
                    cleaned_rows = [[(c or "").replace("\n", " ").strip() for c in r] for r in rows]
                    # Attach to nearest Table caption on this page without rows, else create entry
                    attached = False
                    for t_entry in tables:
                        if t_entry["page"] == pno and not t_entry["rows"]:
                            t_entry["rows"] = cleaned_rows[:25]
                            attached = True
                            break
                    if not attached:
                        tables.append({
                            "table_id": f"Table_p{pno:02d}_{t_idx}",
                            "table_num": f"p{pno}_{t_idx}",
                            "page": pno,
                            "block_id": f"p{pno:02d}_t{t_idx:02d}",
                            "bbox": [round(float(x), 1) for x in ft.bbox],
                            "caption": "",
                            "rows": cleaned_rows[:25],
                        })
        except Exception:
            pass

        pages_out.append({
            "page": pno,
            "status": page_status,
            "garble_ratio": garble,
            "char_count": page_text_len,
            "image_count": rp["image_count"],
            "blocks": page_blocks,
        })

    # Extract figure crops
    extracted_figs = extract_figure_crops_pymupdf(doc, figures, out_dir / "figures", dpi=dpi)

    if ocr_recommended:
        uncertainty.append({
            "target": f"pages {ocr_recommended}",
            "reason": "scanned_or_garbled_pages_detected",
            "details": "Some PDF pages have minimal selectable text or garbled font encoding; run OCR or inspect rendered page images before citing numbers from these pages.",
        })

    # Optional OCR fallback for scanned/garbled pages if tesseract exists
    ocr_pages: dict[int, str] = {}
    if ocr_recommended and shutil.which("tesseract"):
        ocr_dir = out_dir / "ocr_pages"
        ocr_dir.mkdir(parents=True, exist_ok=True)
        for pno in ocr_recommended[:10]:
            page = doc[pno - 1]
            png_p = ocr_dir / f"page_{pno:02d}.png"
            page.get_pixmap(matrix=pymupdf.Matrix(250 / 72.0, 250 / 72.0), alpha=False).save(str(png_p))
            proc = subprocess.run(
                ["tesseract", str(png_p), "stdout", "--psm", "6"],
                capture_output=True, text=True, timeout=30, check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                ocr_pages[pno] = proc.stdout.strip()

    doc.close()

    return {
        "status": "completed",
        "backend": "pymupdf",
        "source_file": str(pdf_path),
        "page_count": len(pages_out),
        "pages": pages_out,
        "sections": sections,
        "figures": figures,
        "extracted_figure_files": extracted_figs,
        "tables": tables,
        "equations": equations,
        "numeric_facts": numeric_facts[:120],
        "ocr_recommended_pages": ocr_recommended,
        "ocr_text_by_page": ocr_pages,
        "uncertainty": uncertainty,
    }


def extract_text_or_json(source_path: Path) -> dict[str, Any]:
    """Fallback ingestion for Markdown, plain text, or material.json inputs."""
    ext = source_path.suffix.lower()
    raw = source_path.read_text(encoding="utf-8", errors="replace")
    if ext == ".json":
        try:
            obj = json.loads(raw)
            raw = json.dumps(obj, indent=2, ensure_ascii=False)
        except Exception:
            pass

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", raw) if p.strip()]
    blocks = []
    sections = []
    figures = []
    tables = []
    numeric_facts = []
    current_section = "Document"

    for idx, para in enumerate(paragraphs, start=1):
        bid = f"p01_b{idx:03d}"
        first = para.splitlines()[0].lstrip("# ").strip()
        if para.startswith("#") or (len(first) <= 100 and SECTION_RE.match(first)):
            current_section = first
            sections.append({"section": current_section, "page": 1, "block_id": bid})
        m_fig = FIG_CAPTION_RE.match(para.replace("\n", " "))
        if m_fig:
            cap = m_fig.group(0).strip()
            figures.append({
                "figure_id": f"Fig. {m_fig.group(1)}",
                "figure_num": m_fig.group(1),
                "page": 1,
                "block_id": bid,
                "bbox": [0, 0, 0, 0],
                "caption": cap[:500],
                "visual_kind": classify_visual_kind(cap),
                "image_path": None,
            })
        m_tbl = TBL_CAPTION_RE.match(para.replace("\n", " "))
        if m_tbl:
            tables.append({
                "table_id": f"Table {m_tbl.group(1)}",
                "table_num": m_tbl.group(1),
                "page": 1,
                "block_id": bid,
                "bbox": [0, 0, 0, 0],
                "caption": m_tbl.group(0).strip()[:500],
                "rows": [],
            })
        if NUMERIC_FACT_RE.search(para):
            numeric_facts.append({"page": 1, "block_id": bid, "section": current_section, "quote": para[:280]})
        blocks.append({"block_id": bid, "section": current_section, "bbox": [0, 0, 0, 0], "max_font_pt": 11.0, "text": para})

    return {
        "status": "completed",
        "backend": "text_json_parser",
        "source_file": str(source_path),
        "page_count": 1,
        "pages": [{"page": 1, "status": "text", "garble_ratio": 0.0, "char_count": len(raw), "image_count": 0, "blocks": blocks}],
        "sections": sections,
        "figures": figures,
        "extracted_figure_files": [],
        "tables": tables,
        "equations": [],
        "numeric_facts": numeric_facts[:120],
        "ocr_recommended_pages": [],
        "ocr_text_by_page": {},
        "uncertainty": [],
    }


def write_digest_markdown(index: dict[str, Any], out_md: Path, max_chars: int = 45000) -> None:
    lines: list[str] = [
        f"# Paper Digest (`{Path(index.get('source_file', 'unknown')).name}`)",
        f"- Backend: `{index.get('backend')}` | Pages: `{index.get('page_count', 0)}` | Status: `{index.get('status')}`",
        "",
        "## Section Outline",
    ]
    for sec in index.get("sections", []):
        lines.append(f"- `[{sec['block_id']}]` (p.{sec['page']}) {sec['section']}")

    lines.append("")
    lines.append("## Figure Registry (Verify `visual_kind` Before Citing as Data)")
    if index.get("figures"):
        for f in index["figures"]:
            img_info = f" | crop: `{f['image_path']}` ({f.get('image_width_px')}x{f.get('image_height_px')}, ar={f.get('aspect_ratio')})" if f.get("image_path") else " | crop: none"
            lines.append(f"- **{f['figure_id']}** `[{f['block_id']}]` (p.{f['page']}, kind=`{f['visual_kind']}`){img_info}: {f['caption']}")
    else:
        lines.append("- (No numbered figure captions detected)")

    lines.append("")
    lines.append("## Table Registry")
    if index.get("tables"):
        for t in index["tables"]:
            rc = len(t.get("rows") or [])
            lines.append(f"- **{t['table_id']}** `[{t['block_id']}]` (p.{t['page']}, rows={rc}): {t['caption']}")
            if t.get("rows"):
                preview = t["rows"][:4]
                for row in preview:
                    lines.append("  | " + " | ".join(str(c)[:40] for c in row) + " |")
    else:
        lines.append("- (No numbered tables detected)")

    if index.get("numeric_facts"):
        lines.append("")
        lines.append("## Key Quantitative Statements (Exact Numbers & Units)")
        for nf in index["numeric_facts"][:35]:
            lines.append(f"- `[{nf['block_id']}]` (p.{nf['page']}, {nf['section']}): {nf['quote']}")

    lines.append("")
    lines.append("## Reading-Order Body Blocks")
    total = sum(len(x) for x in lines)
    truncated = False
    for page in index.get("pages", []):
        lines.append(f"\n### Page {page['page']} (`{page['status']}`)")
        for blk in page.get("blocks", []):
            entry = f"[{blk['block_id']}] {blk['text']}"
            if total + len(entry) > max_chars:
                truncated = True
                break
            lines.append(entry)
            total += len(entry)
        if truncated:
            lines.append("\n... [Digest truncated for context budget; read paper_index.json for full tail blocks]")
            break

    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract structured paper digest, figures, tables, and anchors.")
    parser.add_argument("source", help="Path to paper PDF, Markdown, TXT, or material.json")
    parser.add_argument("--out-dir", default="/app/work/paper", help="Output directory for index, digest, and figures")
    parser.add_argument("--dpi", type=int, default=200, help="DPI for extracted figure crops")
    args = parser.parse_args()

    src = Path(args.source)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if not src.exists():
        res = {"status": "failed", "error": f"missing_file: {src}"}
    elif src.suffix.lower() == ".pdf":
        try:
            import pymupdf  # noqa: F401
            res = extract_pdf_pymupdf(src, out_dir, dpi=args.dpi)
        except Exception:
            if shutil.which("pdftotext"):
                txt_out = out_dir / "pdftotext_raw.txt"
                subprocess.run(["pdftotext", "-layout", str(src), str(txt_out)], check=False)
                res = extract_text_or_json(txt_out)
                res["backend"] = "pdftotext_fallback"
                res["source_file"] = str(src)
            else:
                res = {"status": "failed", "error": "no_pdf_backend_available"}
    else:
        res = extract_text_or_json(src)

    index_path = out_dir / "paper_index.json"
    index_path.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")

    digest_path = out_dir / "paper_digest.md"
    if res.get("status") == "completed":
        write_digest_markdown(res, digest_path)

    summary = {
        "status": res.get("status"),
        "error": res.get("error"),
        "backend": res.get("backend"),
        "page_count": res.get("page_count", 0),
        "sections_count": len(res.get("sections", [])),
        "figures_detected": [
            {"id": f["figure_id"], "page": f["page"], "kind": f["visual_kind"], "crop": f.get("image_path")}
            for f in res.get("figures", [])
        ],
        "tables_detected": [
            {"id": t["table_id"], "page": t["page"], "rows": len(t.get("rows") or [])}
            for t in res.get("tables", [])
        ],
        "numeric_facts_count": len(res.get("numeric_facts", [])),
        "ocr_recommended_pages": res.get("ocr_recommended_pages", []),
        "index_path": str(index_path),
        "digest_path": str(digest_path) if digest_path.exists() else None,
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
