#!/usr/bin/env python3
"""Inspect G04 case inputs, original figure metadata, and Harbor runtime resources.

Deterministic Step-1 helper for sci-figure-text-bilingual skill.
- Reads /input/case.json, task.md, capability_scope.json, font_rules.json, terms.json (optional).
- Inspects original.png dimensions, aspect ratio, color mode, and DPI.
- Discovers environment/resources.yaml and available image-gen / vision / OCR tools
  WITHOUT ever printing secret values or API keys.
- Emits compact stdout summary and writes full structured JSON to --out.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from unicode_typography import FontResolver, analyze_unicode_risks


SECRET_KEY_PATTERNS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASS",
    "AUTH",
    "COOKIE",
    "CRED",
)

RELEVANT_ENV_HINTS = (
    "IMAGE",
    "GENAI",
    "GEMINI",
    "OPENAI",
    "ARK",
    "VOLC",
    "SEEDREAM",
    "DASHSCOPE",
    "QWEN",
    "FLUX",
    "BFL",
    "ANTHROPIC",
    "DEEPSEEK",
    "MODEL",
    "API_BASE",
    "BASE_URL",
    "ENDPOINT",
    "PROXY",
    "NANOBANANA",
    "NANO_BANANA",
    "BOHR",
    "HARBOR",
    "SKILL",
    "RESOURCE",
)


def read_json_safe(path: Path) -> tuple[Any, str | None]:
    if not path.exists():
        return None, "missing"
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace")), None
    except Exception as exc:
        return None, f"json_error: {exc}"


def read_text_safe(path: Path, max_chars: int = 30000) -> tuple[str | None, str | None]:
    if not path.exists():
        return None, "missing"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            return text[:max_chars] + f"\n...[truncated {len(text) - max_chars} chars]", None
        return text, None
    except Exception as exc:
        return None, f"read_error: {exc}"


def inspect_image(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
    }
    if not path.exists():
        return info
    info["bytes"] = path.stat().st_size
    try:
        from PIL import Image  # type: ignore

        with Image.open(path) as img:
            w, h = img.size
            info["width"] = w
            info["height"] = h
            info["aspect_ratio"] = round(w / h, 4) if h else None
            info["orientation"] = "landscape" if w > h else ("portrait" if h > w else "square")
            info["mode"] = img.mode
            info["format"] = img.format
            dpi = img.info.get("dpi")
            if isinstance(dpi, (tuple, list)) and len(dpi) >= 2:
                info["dpi"] = [round(float(dpi[0]), 2), round(float(dpi[1]), 2)]
    except Exception as exc:
        info["pil_error"] = str(exc)
    return info


def inspect_svg(path: Path) -> dict[str, Any]:
    info: dict[str, Any] = {
        "path": str(path),
        "exists": path.exists(),
        "kind": "svg",
    }
    if not path.exists():
        return info
    raw = path.read_bytes()
    info["bytes"] = len(raw)
    try:
        from lxml import etree as ET  # type: ignore

        root = ET.fromstring(
            raw,
            ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, remove_pis=True),
        )
        svg_ns = "{http://www.w3.org/2000/svg}"
        info["root_tag"] = str(root.tag)
        info["width_attr"] = root.get("width")
        info["height_attr"] = root.get("height")
        info["viewBox"] = root.get("viewBox")
        text_nodes = root.findall(f".//{svg_ns}text")
        info["text_element_count"] = len(text_nodes)
        sample_texts: list[dict[str, str]] = []
        for node in text_nodes[:25]:
            sample_texts.append(
                {
                    "id": str(node.get("id") or ""),
                    "text": "".join(node.itertext()),
                }
            )
        info["text_elements_sample"] = sample_texts
    except ImportError:
        info["lxml_error"] = "lxml not installed; SVG XML inspection skipped"
    except Exception as exc:
        info["svg_parse_error"] = str(exc)
    return info


def discover_resources_yaml(extra_roots: list[Path]) -> list[dict[str, Any]]:
    candidates: list[Path] = [
        Path("environment/resources.yaml"),
        Path("environment/resources.yml"),
        Path("/app/environment/resources.yaml"),
        Path("/app/environment/resources.yml"),
        Path("/input/environment/resources.yaml"),
        Path("/environment/resources.yaml"),
        Path("/workspace/environment/resources.yaml"),
    ]
    for root in extra_roots:
        candidates.append(root / "environment" / "resources.yaml")
        candidates.append(root / "resources.yaml")

    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cand in candidates:
        try:
            if cand.exists() and cand.is_file():
                key = str(cand.resolve())
                if key in seen:
                    continue
                seen.add(key)
                text, err = read_text_safe(cand, max_chars=16000)
                found.append(
                    {
                        "path": str(cand),
                        "bytes": cand.stat().st_size,
                        "error": err,
                        "content": text,
                    }
                )
        except Exception:
            continue
    return found


def probe_runtime_capabilities() -> dict[str, Any]:
    py_mods = [
        "PIL",
        "numpy",
        "fontTools",
        "lxml",
        "cv2",
        "pytesseract",
        "rapidocr_onnxruntime",
        "easyocr",
        "matplotlib",
        "openai",
        "google.genai",
        "httpx",
        "requests",
        "yaml",
    ]
    available_python = {
        mod: (importlib.util.find_spec(mod) is not None) for mod in py_mods
    }

    cli_names = [
        "tesseract",
        "fc-match",
        "fc-list",
        "inkscape",
        "rsvg-convert",
        "convert",
        "magick",
        "curl",
        "python3",
    ]
    available_cli = {cmd: shutil.which(cmd) for cmd in cli_names if shutil.which(cmd)}

    # Check relevant env var NAMES only (strictly never expose values!)
    env_vars_present: list[str] = []
    for k, v in sorted(os.environ.items()):
        if not v:
            continue
        upper = k.upper()
        if any(h in upper for h in RELEVANT_ENV_HINTS):
            is_secret = any(s in upper for s in SECRET_KEY_PATTERNS)
            if is_secret:
                env_vars_present.append(f"{k}=<SET_REDACTED>")
            else:
                # Non-secret endpoints/model names are safe to show concisely
                safe_val = v if len(v) <= 120 else v[:120] + "..."
                env_vars_present.append(f"{k}={safe_val}")

    # Probe system fonts (especially CJK + clean sans-serif) if fc-list exists
    cjk_fonts: list[str] = []
    if shutil.which("fc-list"):
        try:
            proc = subprocess.run(
                ["fc-list", ":lang=zh", "family"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode == 0:
                fams = sorted({line.strip().split(",")[0] for line in proc.stdout.splitlines() if line.strip()})
                cjk_fonts = fams[:15]
        except Exception:
            pass

    return {
        "python_modules": available_python,
        "cli_tools": available_cli,
        "relevant_env_vars": env_vars_present,
        "cjk_fonts_sample": cjk_fonts,
        "svg_fast_path_ready": bool(
            available_python.get("lxml")
            and (available_cli.get("inkscape") or available_cli.get("rsvg-convert"))
        ),
        "fonttools_glyph_check_ready": bool(available_python.get("fontTools")),
    }


def extract_task_inline_pairs(task_text: str | None) -> list[dict[str, str]]:
    """Best-effort extraction of quoted or arrow-separated BEFORE -> AFTER pairs from task.md."""
    if not task_text:
        return []
    pairs: list[dict[str, str]] = []
    # Match `A` -> `B`, "A" -> "B", or `A` → `B`
    pat = re.compile(r"[`\"“']([^`\"”'\n]{1,120})[`\"”']\s*(?:->|→|改为|替换为)\s*[`\"“']([^`\"”'\n]{1,120})[`\"”']")
    for idx, m in enumerate(pat.finditer(task_text), start=1):
        pairs.append({"id": f"TASK_PAIR_{idx:02d}", "source": m.group(1), "target": m.group(2)})
    # Also match standalone backticked scientific snippets with non-ASCII symbols
    for idx, m in enumerate(re.finditer(r"`([^`\n]{1,120})`", task_text), start=1):
        snippet = m.group(1)
        if any(ord(c) > 127 for c in snippet) and not any(snippet in (p["source"], p["target"]) for p in pairs):
            pairs.append({"id": f"TASK_SPAN_{idx:02d}", "target": snippet})
    return pairs


def probe_fonts_and_glyphs(
    font_data: Any,
    case_data: dict[str, Any] | None,
    unicode_entries: list[dict[str, str]],
) -> dict[str, Any]:
    """Probe requested fonts via FontResolver and check glyph coverage across target text."""
    families: list[str] = []
    if isinstance(font_data, dict):
        for key in ("family", "cjk_font", "latin_font", "font_family"):
            v = font_data.get(key)
            if isinstance(v, str) and v.strip() and v.strip() not in families:
                families.append(v.strip())
    if isinstance(case_data, dict) and isinstance(case_data.get("font"), dict):
        v = case_data["font"].get("family")
        if isinstance(v, str) and v.strip() and v.strip() not in families:
            families.append(v.strip())

    all_target_chars = "".join(
        str(e.get(k) or "") for e in unicode_entries for k in ("target", "zh", "en", "expected")
    )
    font_checks: list[dict[str, Any]] = []
    for fam in families:
        try:
            res = FontResolver(fam, strict_family=True)
            missing = res.missing_glyphs(all_target_chars) if all_target_chars else []
            font_checks.append(
                {
                    "requested_family": fam,
                    "resolved": True,
                    "meta": res.meta,
                    "missing_glyphs": missing,
                }
            )
        except Exception as exc:
            font_checks.append(
                {
                    "requested_family": fam,
                    "resolved": False,
                    "error": str(exc),
                }
            )
    return {"requested_fonts": families, "checks": font_checks}


def normalize_terms(terms_obj: Any) -> list[dict[str, str]]:
    """Convert arbitrary terms.json structures into a flat normalized entry list."""
    entries: list[dict[str, str]] = []
    if terms_obj is None:
        return entries

    def handle_item(item: Any, idx: int) -> None:
        if isinstance(item, dict):
            src = (
                item.get("source")
                or item.get("en")
                or item.get("english")
                or item.get("original")
                or item.get("from")
                or item.get("term")
                or item.get("key")
                or ""
            )
            tgt = (
                item.get("target")
                or item.get("zh")
                or item.get("chinese")
                or item.get("translation")
                or item.get("to")
                or item.get("replacement")
                or item.get("value")
                or ""
            )
            if src or tgt:
                entries.append(
                    {
                        "id": str(item.get("id") or f"T{idx + 1:02d}"),
                        "source": str(src),
                        "target": str(tgt),
                        "note": str(item.get("note") or item.get("notes") or item.get("location") or ""),
                    }
                )
            else:
                entries.append(
                    {
                        "id": f"T{idx + 1:02d}",
                        "source": json.dumps(item, ensure_ascii=False),
                        "target": "",
                        "note": "raw_dict_entry",
                    }
                )
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            entries.append(
                {
                    "id": f"T{idx + 1:02d}",
                    "source": str(item[0]),
                    "target": str(item[1]),
                    "note": str(item[2]) if len(item) > 2 else "",
                }
            )

    if isinstance(terms_obj, list):
        for i, item in enumerate(terms_obj):
            handle_item(item, i)
    elif isinstance(terms_obj, dict):
        # Check common wrapper keys first
        for wrap_key in ("terms", "glossary", "mappings", "items", "entries", "translations"):
            if isinstance(terms_obj.get(wrap_key), list):
                for i, item in enumerate(terms_obj[wrap_key]):
                    handle_item(item, i)
                return entries
            if isinstance(terms_obj.get(wrap_key), dict):
                for i, (k, v) in enumerate(terms_obj[wrap_key].items()):
                    entries.append({"id": f"T{i + 1:02d}", "source": str(k), "target": str(v), "note": ""})
                return entries
        # Otherwise treat top-level dict as key -> value map (skip metadata keys)
        meta_keys = {"version", "schema", "language", "source_language", "target_language", "description", "notes"}
        idx = 0
        for k, v in terms_obj.items():
            if k in meta_keys:
                continue
            if isinstance(v, (str, int, float)):
                entries.append({"id": f"T{idx + 1:02d}", "source": str(k), "target": str(v), "note": ""})
                idx += 1
            elif isinstance(v, dict):
                handle_item({"source": k, **v}, idx)
                idx += 1
    return entries


def infer_scenario_hints(
    case_data: dict[str, Any] | None,
    task_text: str | None,
    capability_scope: Any,
    has_terms: bool,
) -> dict[str, Any]:
    blob = " ".join(
        [
            str((case_data or {}).get("title") or ""),
            str(task_text or ""),
            json.dumps(capability_scope, ensure_ascii=False) if capability_scope else "",
        ]
    )
    low = blob.lower()

    modes: list[str] = []
    if has_terms or any(k in blob for k in ("词表", "术语表", "对照表", "转中文", "双语", "翻译")) or "bilingual" in low:
        modes.append("terminology_translation_or_bilingual")
    if any(k in blob for k in ("公式", "符号", "上下标", "单位", "希腊")) or re.search(r"formula|symbol|subscript|superscript", low):
        modes.append("formula_and_symbol_correction")
    if any(k in blob for k in ("长标题", "删除", "移除", "去掉", "阈值")) or re.search(r"delete|remove|long title|threshold", low):
        modes.append("long_title_reflow_and_element_deletion")
    if any(k in blob for k in ("定点", "错字", "拼写", "修正", "→", "->")) or not modes:
        modes.append("surgical_typo_or_acronym_fix")

    # Best-effort target language hint (Agent MUST still confirm from task.md & capability_scope.json)
    lang_hint = "confirm_from_task_md"
    if any(k in blob for k in ("中英双语", "双语版本", "双语排版")) or "bilingual" in low:
        lang_hint = "bilingual"
    elif any(k in blob for k in ("转中文", "中文版", "改为中文", "全中文", "输出语言：中文", "输出语言: 中文")):
        lang_hint = "zh"
    elif any(k in blob for k in ("保持英文", "英文版", "英文原语言", "仅修正英文", "english only")):
        lang_hint = "en"

    return {
        "detected_modes": modes,
        "target_language_hint": lang_hint,
        "language_warning": "Verify exact target language from task.md and capability_scope.json; never switch English figures to Chinese just because task.md is written in Chinese.",
    }


def resolve_input_file(input_dir: Path, raw_path: str) -> Path:
    p = Path(raw_path)
    if p.exists():
        return p
    # Map /input/foo -> input_dir/foo for local testing outside container
    name = p.name
    candidate = input_dir / name
    if candidate.exists():
        return candidate
    return p


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect G04 case contract, inputs, image metadata, and Harbor resources.")
    parser.add_argument("--case", default="/input/case.json", help="Path to case.json")
    parser.add_argument("--task", default="/input/task.md", help="Path to task.md")
    parser.add_argument("--input-dir", default="/input", help="Directory containing input files")
    parser.add_argument("--out", default="/app/work/case_brief.json", help="Output path for structured brief JSON")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    case_path = Path(args.case)
    task_path = Path(args.task)

    case_data, case_err = read_json_safe(case_path)
    if case_data and case_data.get("task_file") and not task_path.exists():
        task_path = resolve_input_file(input_dir, str(case_data["task_file"]))
    task_text, task_err = read_text_safe(task_path)

    cap_path = resolve_input_file(input_dir, str((case_data or {}).get("capability_scope") or "/input/capability_scope.json"))
    cap_data, cap_err = read_json_safe(cap_path)

    font_path = resolve_input_file(input_dir, "/input/font_rules.json")
    font_data, font_err = read_json_safe(font_path)

    terms_path = resolve_input_file(input_dir, "/input/terms.json")
    terms_data, terms_err = read_json_safe(terms_path)
    normalized_terms = normalize_terms(terms_data) if terms_data is not None else []

    # Discover all image / SVG inputs in input_dir or case_data
    image_candidates: list[Path] = []
    svg_candidates: list[Path] = []
    if case_data and isinstance(case_data.get("source"), str):
        src_p = resolve_input_file(input_dir, case_data["source"])
        if src_p.suffix.lower() == ".svg":
            svg_candidates.append(src_p)
        elif src_p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"):
            image_candidates.append(src_p)
    if case_data and isinstance(case_data.get("input_files"), list):
        for entry in case_data["input_files"]:
            p_str = entry.get("path") if isinstance(entry, dict) else str(entry)
            if not p_str:
                continue
            resolved = resolve_input_file(input_dir, p_str)
            suf = Path(p_str).suffix.lower()
            if suf == ".svg" and resolved not in svg_candidates:
                svg_candidates.append(resolved)
            elif suf in (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff") and resolved not in image_candidates:
                image_candidates.append(resolved)
    if not image_candidates and not svg_candidates:
        default_svg = input_dir / "original.svg"
        default_img = input_dir / "original.png"
        if default_svg.exists():
            svg_candidates.append(default_svg)
        if default_img.exists():
            image_candidates.append(default_img)
        elif input_dir.exists():
            svg_candidates.extend(sorted(input_dir.glob("*.svg")))
            image_candidates.extend(sorted(input_dir.glob("*.png")))

    images_meta = [inspect_image(p) for p in image_candidates]
    svgs_meta = [inspect_svg(p) for p in svg_candidates]

    # List any extra files in input_dir so nothing is overlooked
    all_input_files: list[dict[str, Any]] = []
    if input_dir.exists():
        for f in sorted(input_dir.iterdir()):
            if f.is_file():
                all_input_files.append({"name": f.name, "path": str(f), "bytes": f.stat().st_size})

    resources_yaml = discover_resources_yaml([input_dir, case_path.parent, Path.cwd()])
    runtime_caps = probe_runtime_capabilities()
    scenario_hints = infer_scenario_hints(case_data, task_text, cap_data, bool(normalized_terms))

    # Build combined entries for Unicode homoglyph + fontTools glyph scan
    unicode_entries: list[dict[str, str]] = list(normalized_terms)
    if case_data and isinstance(case_data.get("labels"), list):
        for lbl in case_data["labels"]:
            if isinstance(lbl, dict):
                unicode_entries.append({k: str(v) for k, v in lbl.items() if isinstance(v, (str, int, float))})
    unicode_entries.extend(extract_task_inline_pairs(task_text))
    unicode_risks = analyze_unicode_risks(unicode_entries)
    font_glyph_probe = probe_fonts_and_glyphs(font_data, case_data, unicode_entries)

    source_kind = "svg" if (svgs_meta and not images_meta) else ("svg_and_raster" if (svgs_meta and images_meta) else "raster")
    if source_kind == "svg" and runtime_caps.get("svg_fast_path_ready"):
        recommended_strategy = "svg_deterministic_fast_path"
    else:
        recommended_strategy = "hybrid_solid_box_or_model_with_pixel_lock"

    output_contract = (case_data or {}).get("output_contract") or {}
    output_root = (case_data or {}).get("output_root") or "/app/output"

    brief = {
        "case_id": (case_data or {}).get("case_id"),
        "topic_id": (case_data or {}).get("topic_id"),
        "title": (case_data or {}).get("title"),
        "source_kind": source_kind,
        "recommended_strategy": recommended_strategy,
        "output_root": output_root,
        "output_contract": output_contract,
        "files_status": {
            "case_json": {"path": str(case_path), "ok": case_data is not None, "error": case_err},
            "task_md": {"path": str(task_path), "ok": task_text is not None, "error": task_err},
            "capability_scope": {"path": str(cap_path), "ok": cap_data is not None, "error": cap_err},
            "font_rules": {"path": str(font_path), "ok": font_data is not None, "error": font_err},
            "terms_json": {
                "path": str(terms_path),
                "present": terms_data is not None,
                "entry_count": len(normalized_terms),
                "error": None if terms_data is not None or terms_err == "missing" else terms_err,
            },
        },
        "all_input_files": all_input_files,
        "original_images": images_meta,
        "original_svgs": svgs_meta,
        "capability_scope": cap_data,
        "font_rules": font_data,
        "terms_normalized": normalized_terms,
        "terms_raw": terms_data,
        "task_md_text": task_text,
        "scenario_hints": scenario_hints,
        "unicode_risks": unicode_risks,
        "font_glyph_probe": font_glyph_probe,
        "resources_yaml_found": resources_yaml,
        "runtime_capabilities": runtime_caps,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")

    # Compact stdout summary for token efficiency
    summary = {
        "brief_written": str(out_path),
        "case_id": brief["case_id"],
        "title": brief["title"],
        "source_kind": source_kind,
        "recommended_strategy": recommended_strategy,
        "output_contract_keys": list(output_contract.keys()) if isinstance(output_contract, dict) else output_contract,
        "original_image": images_meta[0] if images_meta else {"exists": False},
        "original_svg": svgs_meta[0] if svgs_meta else None,
        "has_terms_json": bool(normalized_terms),
        "terms_count": len(normalized_terms),
        "unicode_special_char_count": len(unicode_risks.get("unique_special_chars", [])),
        "unicode_mixed_variant_warnings": unicode_risks.get("mixed_variant_warnings", []),
        "scenario_hints": scenario_hints,
        "resources_yaml_paths": [r["path"] for r in resources_yaml],
        "relevant_env_vars": runtime_caps["relevant_env_vars"][:15],
        "svg_fast_path_ready": runtime_caps.get("svg_fast_path_ready", False),
        "ocr_ready": any(
            runtime_caps["python_modules"].get(m)
            for m in ("pytesseract", "rapidocr_onnxruntime", "easyocr")
        )
        and (
            runtime_caps["python_modules"].get("rapidocr_onnxruntime")
            or runtime_caps["python_modules"].get("easyocr")
            or bool(runtime_caps["cli_tools"].get("tesseract"))
        ),
        "missing_required_inputs": [
            k for k, v in brief["files_status"].items() if k in ("case_json", "task_md") and not v.get("ok")
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
