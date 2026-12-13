#!/usr/bin/env python3
"""Shared helpers for the Academic Presentation Generation & Editing Skill."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

EMU_PER_INCH = 914400
EMU_PER_PT = 12700

PLACEHOLDER_TOKEN_RE = re.compile(
    r"(?:\bTODO\b|\bTBD\b|\bFIXME\b|\bXXX\b|Lorem\s+ipsum|Click\s+to\s+add|"
    r"\[insert\s+[^\]]+\]|\[placeholder[^\]]*\]|待补充|占位符|此处插入)",
    re.IGNORECASE,
)


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def read_text_safe(path: Path, max_chars: int | None = None) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    if max_chars is not None and len(text) > max_chars:
        return text[:max_chars] + f"\n...[truncated {len(text) - max_chars} chars]"
    return text


def atomic_write_text(path: Path, content: str) -> None:
    ensure_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        tmp_path.replace(path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, data: Any, indent: int = 2) -> None:
    content = json.dumps(data, ensure_ascii=False, indent=indent) + "\n"
    atomic_write_text(path, content)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def emu_to_in(val: int | float | None) -> float:
    if val is None:
        return 0.0
    return round(float(val) / EMU_PER_INCH, 3)


def in_to_emu(val: float) -> int:
    return int(round(float(val) * EMU_PER_INCH))


def emu_to_pt(val: int | float | None) -> float:
    if val is None:
        return 0.0
    return round(float(val) / EMU_PER_PT, 2)


def has_python_pkg(pkg_name: str) -> bool:
    return importlib.util.find_spec(pkg_name) is not None


def find_executable(names: list[str]) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def probe_environment() -> dict[str, Any]:
    """Detect available Python packages, CLI renderers, and installed fonts."""
    py_pkgs = {
        pkg: has_python_pkg(pkg)
        for pkg in ("pptx", "fitz", "PIL", "lxml", "matplotlib", "pdfplumber", "pypdf")
    }
    cli_tools = {
        "soffice": find_executable(["soffice", "libreoffice"]),
        "pdftoppm": find_executable(["pdftoppm"]),
        "pdftotext": find_executable(["pdftotext"]),
        "pdfimages": find_executable(["pdfimages"]),
        "fc_list": find_executable(["fc-list"]),
        "tesseract": find_executable(["tesseract"]),
    }

    fonts: list[str] = []
    if cli_tools["fc_list"]:
        try:
            proc = subprocess.run(
                [cli_tools["fc_list"], ":", "family"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0:
                seen: set[str] = set()
                for line in proc.stdout.splitlines():
                    for fam in line.split(","):
                        cleaned = fam.strip()
                        if cleaned and cleaned not in seen:
                            seen.add(cleaned)
                fonts = sorted(seen)
        except Exception:
            fonts = []

    return {
        "python_packages": py_pkgs,
        "cli_tools": cli_tools,
        "installed_font_count": len(fonts),
        "installed_fonts_sample": fonts[:60],
        "installed_fonts_all": fonts,
    }


def char_visual_width(ch: str) -> float:
    """Estimate character width in Latin 'en' units (CJK full-width ~= 1.85)."""
    ea = unicodedata.east_asian_width(ch)
    if ea in ("W", "F"):
        return 1.85
    if ch.isupper():
        return 1.15
    if ch in "ilI1.,;:|!'`":
        return 0.55
    if ch in "mwMW@":
        return 1.35
    return 0.95


def text_visual_units(text: str) -> float:
    return sum(char_visual_width(ch) for ch in text)


def estimate_text_height_pt(
    paragraphs: list[tuple[str, float, float]],
    box_width_in: float,
    margin_lr_in: float = 0.18,
    margin_tb_in: float = 0.10,
) -> tuple[float, int]:
    """Estimate total rendered height in points and wrapped line count.

    Args:
        paragraphs: list of (text, font_size_pt, space_after_pt)
        box_width_in: text frame width in inches
    Returns:
        (estimated_height_pt, total_lines)
    """
    usable_w_pt = max(24.0, (box_width_in - margin_lr_in) * 72.0)
    total_h_pt = margin_tb_in * 72.0
    total_lines = 0
    for raw_text, font_pt, space_after in paragraphs:
        fp = max(6.0, font_pt)
        # Approximate average Latin char width at 0.52 * font_size_pt
        units_per_line = max(4.0, usable_w_pt / (fp * 0.54))
        sublines = raw_text.splitlines() or [""]
        for sub in sublines:
            units = text_visual_units(sub)
            n_lines = max(1, int(math.ceil(units / units_per_line)))
            total_lines += n_lines
            total_h_pt += n_lines * (fp * 1.24)
        total_h_pt += max(0.0, space_after)
    return round(total_h_pt, 1), total_lines


def compact_text(text: str, max_len: int = 160) -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if len(s) <= max_len:
        return s
    return s[: max_len - 3] + "..."


def has_placeholder_tokens(text: str) -> list[str]:
    if not text:
        return []
    return list({m.group(0) for m in PLACEHOLDER_TOKEN_RE.finditer(text)})


def safe_rel_or_abs(path: Path, base: Path | None = None) -> str:
    if base is not None:
        try:
            return path.resolve().relative_to(base.resolve()).as_posix()
        except Exception:
            pass
    return path.as_posix()
